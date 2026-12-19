"""Safety before models; atomic conversation/draft/event/processing completion."""
import json
from uuid import uuid4
from datetime import datetime
from gortex_axi.tasks import TaskError
from gortex_axi.tasks.runtime import stamp,instant
from gortex_axi.contracts.canonical import action_digest
from gortex_axi.auth import Policy
from franco.coordination.repository import one,rows,CoordinationRepository
from franco.events import DomainEvents
from franco.models.conversation import Conversation,Message
from franco.models.prospect import Prospect
from franco.outreach import strip_quoted,build_footer

class ReplyProcessor:
 def __init__(self,handler,inbox):
  self.h=handler;self.inbox=inbox;self.state=handler.state;self.clock=inbox.clock;self.events=DomainEvents(self.state,Policy([],self.clock),self.clock)
 def cause(self,event):return action_digest({'producer':self.inbox.producer,'event':event})[7:]
 async def owned(self,db,event,token):
  work=await one(db,'SELECT * FROM franco_inbox_work WHERE producer_id=? AND event_id=?',(self.inbox.producer,event))
  if not work or work['state']!='processing' or work['claim_token']!=token or instant(work['claim_until'])<=self.clock.now():raise TaskError('inbound_claim_fenced')
 async def acknowledge(self,db,event,token):
  await self.inbox.acknowledge(event,token,success=True,db=db)
  await db.execute('INSERT OR IGNORE INTO processed_replies(reply_id) VALUES (?)',(self.inbox.producer+':'+event,))
 async def safety(self,event,token,msg,deterministic):
  cause=self.cause(event)
  source=getattr(self.state,'introduction_reply_source',None)
  correlated=source.correlate_reply(msg) if source else None
  async with self.state.transaction() as db:
   await self.owned(db,event,token);repo=CoordinationRepository(db,self.state.owner_id)
   if correlated and not await repo.load('franco.introduction_replies',cause):
    selected=await one(db,'SELECT company_id FROM prospects WHERE id=?',(correlated['prospect_id'],))
    permit=await repo.load('franco.account_permits',correlated['action_id'])
    if not selected or selected[0]!=correlated['company_id'] or not permit or permit[1]['permit']['reservation_id']!=correlated['reservation_id']:raise TaskError('reply_identity_changed')
    await db.execute("UPDATE account_controls SET stop_reason='account_reply_observed',epoch=epoch+1,context_revision=context_revision+1 WHERE company_id=?",(correlated['company_id'],))
    await db.execute('UPDATE account_reservations SET reply_observed=1 WHERE reservation_id=?',(correlated['reservation_id'],))
    await db.execute("UPDATE outbox SET status='cancelled',revision=revision+1,error='stop_on_reply' WHERE kind='sequence' AND status IN ('pending_review','approved') AND prospect_id IN (SELECT id FROM prospects WHERE company_id=?)",(correlated['company_id'],))
    if deterministic=='unsubscribe':await db.execute("INSERT OR IGNORE INTO suppressions(value,kind,reason,source) VALUES (?,'email','opt_out','reply')",(msg.from_email.casefold(),))
    await repo.put('franco.introduction_replies',cause,dict(correlated,kind='reply_observed',verified_meeting=False))
    await self.events.append(db,correlated['company_id'],'reply.observed',{'prospect_id':correlated['prospect_id'],'action_id':correlated['action_id'],'reservation_id':correlated['reservation_id'],'reason':'accepted_message_header_correlation'},event_id='intro_reply_'+cause,operation_id=correlated['action_id'])
   people=await rows(db,'SELECT * FROM prospects WHERE lower(email)=?',(msg.from_email.lower(),))
   for p in people:
    company=p['company_id'] or 'unresolved:'+p['id'];key=cause+':'+p['id'];existing=await repo.load('franco.reply_safety',key)
    if existing:continue
    if p['company_id']:
     await db.execute('INSERT OR IGNORE INTO account_controls(company_id) VALUES (?)',(company,))
     await db.execute("UPDATE account_controls SET stop_reason='account_reply_observed',epoch=epoch+1,context_revision=context_revision+1 WHERE company_id=?",(company,))
     await db.execute('UPDATE account_reservations SET reply_observed=1 WHERE company_id=?',(company,))
    status='opted_out' if deterministic=='unsubscribe' else 'replied'
    await db.execute('UPDATE prospects SET status=?,updated_at=? WHERE id=?',(status,stamp(self.clock.now()),p['id']))
    await db.execute("UPDATE outbox SET status='cancelled',revision=revision+1,error='stop_on_reply' WHERE kind='sequence' AND status IN ('pending_review','approved') AND (prospect_id=? OR prospect_id IN (SELECT id FROM prospects WHERE company_id=?))",(p['id'],company))
    if deterministic=='unsubscribe':await db.execute("INSERT OR IGNORE INTO suppressions(value,kind,reason,source) VALUES (?,'email','opt_out','reply')",(p['email'],))
    await repo.put('franco.reply_safety',key,{'kind':'reply_observed','prospect_id':p['id'],'company_id':p['company_id'],'from_email':p['email'],'observed_at':stamp(self.clock.now()),'deterministic_intent':deterministic,'authority':'provider_observed_inbound'})
    await self.events.append(db,company,'reply.observed',{'prospect_id':p['id'],'state':status,'reason':'human_reply_observed'},event_id='reply_observed_'+action_digest(key)[7:])
   return [dict(p) for p in people]
 async def observe_only(self,event,token,msg):
  from franco.agents.handler import OPT_OUT_PATTERNS,ESCALATION_PATTERNS,is_auto_reply
  if msg.is_bounce:return
  compliance=getattr(self.h.config,'compliance',None);footer=build_footer(compliance,self.h.config.persona) if compliance else ''
  text=strip_quoted(msg.body,footer).lower();subject=msg.subject.lower()
  kind='unsubscribe' if any(p in text or p in subject for p in OPT_OUT_PATTERNS) else 'escalate' if any(p in text for p in ESCALATION_PATTERNS) else ''
  if kind or not is_auto_reply(msg.headers,msg.subject):await self.safety(event,token,msg,kind)
 async def process(self,event,token,msg):
  from franco.agents.handler import OPT_OUT_PATTERNS,ESCALATION_PATTERNS,is_auto_reply,AUTO_REPLY_INTENTS
  if msg.is_bounce:return await self.bounce(event,token,msg)
  compliance=getattr(self.h.config,'compliance',None);footer=build_footer(compliance,self.h.config.persona) if compliance else '';text=strip_quoted(msg.body,footer);lower=text.lower();subject=msg.subject.lower()
  deterministic='unsubscribe' if any(p in lower or p in subject for p in OPT_OUT_PATTERNS) else 'escalate' if any(p in lower for p in ESCALATION_PATTERNS) else ''
  if not deterministic and is_auto_reply(msg.headers,msg.subject):
   async with self.state.transaction() as db:await self.owned(db,event,token);await self.acknowledge(db,event,token)
   return
  people=await self.safety(event,token,msg,deterministic)
  cause=self.cause(event)
  if len(people)!=1:
   async with self.state.transaction() as db:
    await self.owned(db,event,token);await CoordinationRepository(db,self.state.owner_id).put('franco.reply_results',cause,{'state':'needs_identity_review' if people else 'unmatched','kind':'reply_observed','meeting_verified':False});await self.acknowledge(db,event,token)
   return
  p=Prospect(**people[0]);intent=deterministic or (await self.h._classify_intent(text,p) if text else 'escalate')
  # Model classification is a separate observation; it never clears a safety stop.
  async with self.state.read_snapshot() as db:
   stored=await one(db,'SELECT * FROM conversations WHERE prospect_id=? ORDER BY updated_at DESC,id LIMIT 1',(p.id,));stored=dict(stored) if stored else None
  convo=Conversation(id=stored['id'] if stored else uuid4().hex[:12],prospect_id=p.id,campaign_id=stored['campaign_id'] if stored else await self.state.latest_campaign_for_prospect(p.id),thread=Conversation.thread_from_json(stored['thread_json']) if stored else [],stage=stored['stage'] if stored else 'initial_outreach')
  convo.thread.append(Message(sender='prospect',content=text));convo.intent=intent;convo.stage=self.h._determine_stage(intent,convo.stage,text)
  response='';recontact=''
  if intent in AUTO_REPLY_INTENTS:response=await self.h._generate_response(intent,text,p,convo)
  if intent=='unsubscribe' and compliance and getattr(compliance,'send_opt_out_ack',False):response=compliance.opt_out_ack
  if intent=='not_interested':
   closing=((getattr(getattr(self.h.config,'outreach',None),'reply_templates',{}) or {}).get('not_interested','')).strip();sign=(self.h.config.persona.name or '').split(' ')[0];response=closing+('\n\n'+sign if closing and sign else '')
  if intent=='later':recontact=await self.h._extract_recontact_date(text)
  convo.status='closed' if intent in {'unsubscribe','not_interested'} else 'needs_human' if intent=='escalate' or intent in AUTO_REPLY_INTENTS and not response else 'paused' if intent=='later' else 'open'
  if intent in {'unsubscribe','not_interested'}:convo.stage='closed_lost'
  async with self.state.transaction() as db:
   await self.owned(db,event,token);repo=CoordinationRepository(db,self.state.owner_id)
   current=await one(db,'SELECT * FROM prospects WHERE id=?',(p.id,))
   if not current or current['company_id']!=p.company_id or current['email']!=p.email:raise TaskError('reply_identity_changed')
   if await repo.load('franco.reply_results',cause):raise TaskError('reply_already_processed')
   current_convo=await one(db,'SELECT * FROM conversations WHERE id=?',(convo.id,))
   if stored:
    if not current_convo or current_convo['revision']!=stored['revision'] or current_convo['thread_json']!=stored['thread_json']:raise TaskError('conversation_changed')
    await db.execute('UPDATE conversations SET thread_json=?,intent=?,stage=?,status=?,revision=revision+1,updated_at=? WHERE id=?',(convo.thread_json(),intent,convo.stage,convo.status,stamp(self.clock.now()),convo.id))
   else:
    if await one(db,'SELECT 1 FROM conversations WHERE prospect_id=?',(p.id,)):raise TaskError('conversation_changed')
    await db.execute('INSERT INTO conversations(id,prospect_id,campaign_id,channel,thread_json,intent,stage,status) VALUES (?,?,?,?,?,?,?,?)',(convo.id,p.id,convo.campaign_id,'email',convo.thread_json(),intent,convo.stage,convo.status))
   status={'unsubscribe':'opted_out','not_interested':'lost','later':'paused'}.get(intent,'replied')
   await db.execute('UPDATE prospects SET status=?,recontact_after=?,updated_at=? WHERE id=?',(status,recontact,stamp(self.clock.now()),p.id))
   if response:
    override=await one(db,"SELECT value FROM settings WHERE key='autopilot'");policy_on=override and override[0]=='on' or not override and not self.h.config.channels.email.require_approval
    # Reply-only cause; cannot become an introduction/order or a second response.
    subject=msg.subject if msg.subject.lower().startswith('re:') else 'Re: '+msg.subject if msg.subject else 'Re: your note'
    await db.execute("INSERT INTO outbox(id,prospect_id,conversation_id,kind,to_email,subject,body,send_at,status,provider,thread_ref,in_reply_to,causation_ref) VALUES (?,?,?,'reply',?,?,?,?,?,?,?,?,?)",(uuid4().hex[:12],p.id,convo.id,p.email,subject,response,stamp(self.clock.now()),'approved' if policy_on else 'pending_review',self.h.provider.name,msg.thread_ref,msg.message_id,cause+':'+intent))
   outcome={'kind':'intent_classified','intent':intent,'classification':'deterministic' if deterministic else 'model_classified','prospect_id':p.id,'conversation_id':convo.id,'causation_ref':cause,'response_prepared':bool(response),'meeting_reported':convo.stage=='closed_won' or any(phrase in text.lower() for phrase in ['booked','meeting confirmed','scheduled the meeting']),'meeting_verified':False}
   await repo.put('franco.reply_results',cause,outcome)
   if outcome['meeting_reported']:await repo.put('franco.meeting_reports',cause,{'kind':'meeting_reported','source':'model/caller_reported','verified':False,'prospect_id':p.id})
   company=p.company_id or 'unresolved:'+p.id
   await self.events.append(db,company,'intent.classified',{'prospect_id':p.id,'state':intent},event_id='intent_'+cause)
   hook=getattr(self.h,'before_reply_commit',None)
   if hook:await hook(db)
   await self.acknowledge(db,event,token)
 async def bounce(self,event,token,msg):
  item,reason,matched=await self.h._match_bounce(msg)
  async with self.state.transaction() as db:
   await self.owned(db,event,token)
   if item and matched=='message-id':
    row=await one(db,"SELECT * FROM outbox WHERE id=? AND status='sent' AND error!='bounced'",(item['id'],))
    if row:
     p=await one(db,'SELECT * FROM prospects WHERE id=?',(row['prospect_id'],));company=p['company_id'] or 'unresolved:'+p['id']
     await db.execute("UPDATE outbox SET error='bounced' WHERE id=?",(row['id'],))
     await db.execute("UPDATE prospects SET email_status='invalid',email_verified=0 WHERE id=?",(p['id'],))
     await db.execute("UPDATE outbox SET status='cancelled',revision=revision+1,error='bounced' WHERE prospect_id=? AND status IN ('pending_review','approved')",(p['id'],))
     await db.execute("INSERT INTO settings(key,value) VALUES ('bounce_count','1') ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1")
     count=int((await one(db,"SELECT value FROM settings WHERE key='bounce_count'"))[0]);sent=(await one(db,"SELECT COUNT(*) FROM outbox WHERE status='sent'"))[0];rate=getattr(self.h.config.channels.email,'max_bounce_rate',.05)
     if sent>=10 and rate>0 and count/sent>rate:await db.execute("INSERT INTO settings(key,value) VALUES ('sending_paused','bounce_rate_exceeded') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
     await self.events.append(db,company,'bounce.observed',{'prospect_id':p['id'],'reason':'provider_message_reference','state':'address_invalid'},event_id='bounce_'+self.cause(event))
   elif item and matched!='message-id':
    await db.execute("INSERT OR IGNORE INTO actions(id,action_type,agent,details_json) VALUES (?,'bounce_needs_review','handler',?)",('bounce_review_'+self.cause(event),json.dumps({'to':item['to_email'],'outbox_id':item['id'],'reason':'address_only_requires_review'})))
   await self.acknowledge(db,event,token)
