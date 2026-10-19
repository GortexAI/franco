"""Owner-local final mail boundary over shared AXI records and async owner tx.

No transaction spans the provider call. Dispatching/unknown pins are retained.
Only the designated executor owns the configured provider object.
"""
import inspect,json,threading
from datetime import timedelta,timezone,datetime
from uuid import uuid4
from typing import Annotated,Literal
from pydantic import Field
from gortex_axi.auth import Grant,Principal,Policy,Scope
from gortex_axi.config import Clock,RuntimeConfig
from gortex_axi.contracts import Proposal,DispatchReceipt
from gortex_axi.contracts.extensions import register_domain_contract
from gortex_axi.contracts.canonical import action_digest
from gortex_axi.connectors.models import DTO,Id,PreparedAction
from gortex_axi.discovery import Registry,Registration
from gortex_axi.tasks import Runtime,TaskError
from gortex_axi.tasks.runtime import stamp,instant
from gortex_axi.actions.proposals import Proposals
from franco.coordination.repository import one,rows,CoordinationRepository
from franco.coordination.admission import policy_fingerprint,WriterAdmission
from franco.events import DomainEvents
from franco.gate import pre_send_check
from franco.models.prospect import Prospect
from franco.outreach import build_footer,compliance_problem,unsubscribe_headers

PREPARE='franco.prepare_outbox.v1';EXECUTE='franco.execute_outbox.v1';PURPOSE='campaign.send'
BUDGET=dict(max_child_calls=0,max_depth=0,max_external_actions=0,max_model_calls=0,max_input_tokens=0,max_output_tokens=0)
class Selection(DTO):
 outbox_id:Id
 revision:Annotated[int,Field(ge=1)]
class Prepared(DTO):
 proposal:Proposal
class Execution(DTO):
 action_id:Id
 proposal_id:Id
 proposal_revision:Annotated[int,Field(ge=1)]
class Executed(DTO):
 receipt:DispatchReceipt

def install(registry,account):
 for name,req,res,effect in [(PREPARE,Selection,Prepared,'local_write'),(EXECUTE,Execution,Executed,'external_action')]:
  register_domain_contract(name,req,res)
  cap={'name':name,'summary':'Exact ordinary owner-local outbox action; no introduction or order authority.','when_to_use':'Configured owner-local executor only.','effect':effect,'allowed_caller_classes':['owner','executor'],'implementation_status':'implemented','availability':'authorized','input_schema':name+'.input.schema.json','result_schema':name+'.result.schema.json','preconditions':['Current exact owner approval and all final domain checks.'],'errors':['scope_denied','context_changed','approval_invalidated'],'completion_means':'Stored proposal or provider submission observation, never delivery.','does_not_imply':['Consent, receipt, a reply or a meeting.'],'implementation_tasks':['F-005'],'examples':{'request':'local','result':'local'}}
  proposal={'proposal_id':'p','revision':1,'state':'awaiting_approval','action_id':'a','action_digest':'sha256:'+'0'*64,'domain':'cold_outreach','execution_payload_ref':'payload','dependency_refs':[],'created_at':'2026-10-18T00:00:00Z','expires_at':'2027-01-01T00:00:00Z','reservation_id':None,'review_ref':'review'}
  value={'outbox_id':'o','revision':1} if name==PREPARE else {'action_id':'a','proposal_id':'p','proposal_revision':1}
  receipt={'action_id':'a','attempt_id':'t','receipt_revision':1,'state':'prepared','executor_id':'local-mail-executor','connector_account_id':'mailbox','provider':'fake','provider_message_id':None,'provider_thread_id':None,'provider_evidence_ref':None,'observed_at':'2026-10-18T00:00:00Z','acceptance_level':'none','reconciliation_required':False,'error':None}
  example={'version':'axi.task.v1','request_id':'local','idempotency_key':'local','capability':name,'purpose':PURPOSE,'input':value,'deadline_at':'2027-01-01T00:00:00Z','budget':dict(BUDGET,max_external_actions=1 if name==EXECUTE else 0)}
  registry.register(Registration(cap,lambda v,p:None,example,{'proposal':proposal} if name==PREPARE else {'receipt':receipt},scope_resolver=lambda v:Scope(accounts={account})))

class OwnerRuntime(Runtime):
 def __init__(self,*a,**kw):super().__init__(*a,**kw);self.owner_connection=threading.local()
 def transaction(self,db=None):return super().transaction(db or getattr(self.owner_connection,'db',None))

class Dispatch:
 def __init__(self,state,config,provider):
  self.state=state;self.config=config;self._provider=provider;self.clock=state.clock or Clock();self.runtime=None
  identity=getattr(config.persona,'email','')
  self.binding={'provider':provider.name,'sender_identity':identity,'account_id':'mail_'+action_digest({'provider':provider.name,'identity':identity})[7:31],'revision':1}
  self.account=self.binding['account_id']
 async def initialize(self):
  if self.runtime:return
  await WriterAdmission(self.state).initialize()
  grants=[Grant('local-outbox-'+role,self.state.owner_id,caller,{PREPARE,EXECUTE},{PURPOSE},{'read','local_write','external_action'},Scope(accounts={self.account}),self.clock.now()+timedelta(days=365),dict(BUDGET,max_external_actions=1),caller_classes={role}) for role,caller in [('owner','local-owner'),('executor','local-mail-executor')]]
  self.policy=Policy(grants,self.clock);self.owner=Principal(self.state.owner_id,'local-owner',grants[0].grant_id,1,'owner','control');self.executor=Principal(self.state.owner_id,'local-mail-executor',grants[1].grant_id,1,'executor','worker')
  registry=Registry('franco-outbox',self.policy);install(registry,self.account)
  self.runtime=OwnerRuntime(RuntimeConfig(owner_id=self.state.owner_id,database_path=self.state.db_path,journal_mode='wal'),registry,clock=self.clock)
  self.proposals=Proposals(self.runtime);self.events=DomainEvents(self.state,self.policy,self.clock)
  async with self.state.transaction() as db:
   await db.execute('INSERT INTO franco_send_accounts VALUES (?,?) ON CONFLICT(provider) DO UPDATE SET document=excluded.document',(self._provider.name,json.dumps(self.binding,sort_keys=True)))
 async def sync(self,db,callback):
  def run(con):
   self.runtime.owner_connection.db=con
   try:return callback(con)
   finally:self.runtime.owner_connection.db=None
  return await CoordinationRepository(db,self.state.owner_id).run_sync(run)
 async def payload(self,db,item):
  p=await one(db,'SELECT * FROM prospects WHERE id=?',(item['prospect_id'],))
  if not p:raise TaskError('target_account_mismatch')
  if item['kind'] not in {'sequence','reply'}:raise PermissionError('Ordinary campaign/reply only')
  if item['provider'] and item['provider']!=self._provider.name:raise TaskError('sender_account_changed')
  return {'outbox_id':item['id'],'outbox_revision':item['revision'],'kind':item['kind'],'prospect_id':p['id'],'company_id':p['company_id'] or 'unresolved:'+action_digest(p['email'].rsplit('@',1)[-1])[7:31],'recipient':item['to_email'],'identity_email':p['email'],'account_id':self.account,'sender':self.binding,'channel':'email','recipients':[item['to_email']],'subject':item['subject'],'body':item['body'],'thread_ref':item['thread_ref'],'in_reply_to':item['in_reply_to'],'policy_digest':policy_fingerprint(self.config)}
 async def _prepare(self,db,item):
  payload=await self.payload(db,item);binding=action_digest(payload)
  old=await one(db,'SELECT * FROM franco_outbox_actions WHERE outbox_id=? AND revision=? AND binding_digest=?',(item['id'],item['revision'],binding))
  if old:return await self.sync(db,lambda con:self.proposals.get(old['proposal_id'],self.owner,operator=True)['proposal'])
  key='outbox:'+item['id']+':'+str(item['revision'])+':'+binding[7:]
  request={'version':'axi.task.v1','request_id':key,'idempotency_key':key,'capability':PREPARE,'purpose':PURPOSE,'input':{'outbox_id':item['id'],'revision':item['revision']},'deadline_at':stamp(self.clock.now()+timedelta(days=30)),'budget':BUDGET}
  task=await self.sync(db,lambda con:self.runtime.submit_task(request,self.owner,db=con))
  doc=await self.sync(db,lambda con:self.proposals.create(task['task_id'],self.owner,payload,action_capability=EXECUTE,domain='cold_outreach',expires_at=request['deadline_at'],db=con))
  await db.execute('INSERT INTO franco_outbox_actions VALUES (?,?,?,?,?)',(item['id'],item['revision'],binding,doc['proposal_id'],doc['action_id']))
  def complete_preparation(con):
   self.runtime._save(con,self.runtime._row(con,task['task_id']),'completed',result={'proposal':doc},result_validity='current')
   con.execute("UPDATE axi_steps SET state='completed',generation=generation+1 WHERE task_id=?",(task['task_id'],))
  await self.sync(db,complete_preparation)
  return doc
 async def prepare(self,item_id):
  await self.initialize()
  async with self.state.transaction() as db:
   row=await one(db,'SELECT * FROM outbox WHERE id=?',(item_id,))
   if not row:raise TaskError('inaccessible_object',status=404)
   return await self._prepare(db,row)
 async def approve(self,item_id,expected_revision,*,expected_digest=None):
  await self.initialize()
  async with self.state.transaction() as db:
   row=await one(db,'SELECT * FROM outbox WHERE id=?',(item_id,))
   if not row or row['revision']!=expected_revision or row['status'] not in {'pending_review','approved'}:raise TaskError('revision_conflict')
   doc=await self._prepare(db,row)
   if expected_digest and expected_digest!=doc['action_digest']:raise TaskError('revision_conflict')
   approval=await self.sync(db,lambda con:self.proposals.decide(doc['proposal_id'],self.owner,expected_revision=doc['revision'],action_digest=doc['action_digest'],decision='approve'))
   await db.execute("UPDATE outbox SET status='approved' WHERE id=?",(item_id,));return approval
 async def checks(self,db,item,payload):
  if item['status'] not in {'approved','failed'} or await self.payload(db,item)!=payload:raise TaskError('context_changed')
  if item['send_at'] and instant(item['send_at'].replace('Z','+00:00') if item['send_at'].endswith('Z') else item['send_at']+('+00:00' if '+' not in item['send_at'][10:] else ''))>self.clock.now():raise TaskError('not_due')
  cfg=self.config;email=cfg.channels.email
  if not email.enabled or not self._provider.is_configured():raise TaskError('channel_unavailable')
  paused=await one(db,"SELECT value FROM settings WHERE key='sending_paused'")
  if paused and paused[0]:raise TaskError('sending_paused')
  p=await one(db,'SELECT * FROM prospects WHERE id=?',(item['prospect_id'],));company=p['company_id'] or payload['company_id']
  if p['campaign_admission'] not in {'legacy_allowed','enrolled'}:raise TaskError('campaign_enrollment_required')
  if item['to_email'].lower()!=p['email'].lower():raise TaskError('target_account_mismatch')
  # Reply acknowledgments may target an opted-out person; content gates still apply.
  if item['kind']=='sequence':
   if await one(db,"SELECT 1 FROM prospects WHERE (id=? OR company_id=?) AND status IN ('replied','opted_out','lost','meeting','closed','paused','suppressed')",(p['id'],company)):raise TaskError('account_blocked')
   if await one(db,'SELECT 1 FROM suppressions WHERE value IN (?,?)',(item['to_email'].lower(),item['to_email'].rsplit('@',1)[-1].lower())):raise TaskError('suppressed')
   compliance=getattr(cfg,'compliance',None)
   if compliance_problem(compliance):raise TaskError('compliance_required')
   outreach=getattr(cfg,'outreach',None)
   if outreach and outreach.preview_accounts>0 and item['campaign_id']:
    c=await one(db,'SELECT campaign_key FROM campaigns WHERE id=?',(item['campaign_id'],))
    if c and c[0] in outreach.sequence_keys() and not (lambda v:v and v[0])(await one(db,'SELECT value FROM settings WHERE key=?',('signoff:'+c[0],))):raise TaskError('preview_required')
   if item['step']>1:
    prev=await one(db,'SELECT status FROM outbox WHERE campaign_id=? AND prospect_id=? AND step=?',(item['campaign_id'],p['id'],item['step']-1))
    if prev and prev[0]!='sent':raise TaskError('prior_step_required')
  compliance=getattr(cfg,'compliance',None);footer=build_footer(compliance,cfg.persona) if compliance else ''
  gate=pre_send_check(item['to_email'],item['subject'],item['body'],prospect=Prospect(**dict(p)),allow_risky=getattr(email,'send_to_risky',False),kind=item['kind'],required_footer=footer,blocked_phrases=tuple(getattr(compliance,'blocked_claims',[]) or []))
  if not gate:raise TaskError('content_gate')
  control=await one(db,'SELECT * FROM account_controls WHERE company_id=?',(company,))
  if control and (control['reservation_id'] or control['stop_reason'] and item['kind']=='sequence'):raise TaskError('account_blocked')
  if await one(db,"SELECT 1 FROM account_admissions WHERE company_id=? AND kind='dispatch' AND state='claimed'",(company,)):raise TaskError('account_pinned')
  # F010 writes this current coverage barrier. Missing coverage is not invented.
  barrier=await one(db,"SELECT value FROM settings WHERE key='reply_coverage_required'")
  if barrier and barrier[0]=='1':
   observed=await one(db,'SELECT payload FROM axi_records WHERE namespace=? AND record_id=?',('franco.inbox_coverage',self.account))
   if not observed:raise TaskError('reply_coverage_unknown')
   v=json.loads(observed[0])
   if v['completeness']!='complete' or instant(v['valid_until'])<=self.clock.now():raise TaskError('reply_coverage_unknown')
   if await one(db,"SELECT 1 FROM franco_inbox_work WHERE producer_id=? AND state!='processed'",('mail:'+self._provider.name+':'+self.account,)):raise TaskError('reply_processing_pending')
  day=self.clock.now().date().isoformat()
  reserved=(await one(db,"SELECT COUNT(*) FROM franco_send_quota WHERE account_id=? AND quota_day=? AND state IN ('reserved','consumed')",(self.account,day)))[0]
  historical=(await one(db,"SELECT COUNT(*) FROM outbox o WHERE o.status='sent' AND substr(o.sent_at,1,10)=? AND NOT EXISTS (SELECT 1 FROM franco_outbox_actions b JOIN franco_send_quota q USING(action_id) WHERE b.outbox_id=o.id)",(day,)))[0]
  if reserved+historical>=email.max_daily_sends:raise TaskError('quota_exhausted')
  return company,day,control['epoch'] if control else 1
 async def authorize(self,item_id,expected_revision,*,retry_failed=False):
  await self.initialize()
  rollout=getattr(self.state,'coordination_rollout',None)
  if rollout:rollout.guard_send(self.account,self.executor.caller_id,coordinated=False)
  async with self.state.transaction() as db:
   item=await one(db,'SELECT * FROM outbox WHERE id=?',(item_id,))
   if not item or item['revision']!=expected_revision:raise TaskError('revision_conflict')
   doc=await self._prepare(db,item);payload=await self.payload(db,item)
   existing=await one(db,'SELECT t.* FROM axi_attempts t WHERE action_id=? ORDER BY rowid DESC LIMIT 1',(doc['action_id'],))
   if existing:
    if not retry_failed:return dict(existing),None
    previous=json.loads(existing['receipt'] or '{}')
    if existing['state']!='failed' or not previous.get('provider_evidence_ref'):raise TaskError('retry_not_proven_safe')
   elif retry_failed:raise TaskError('retry_not_proven_safe')
   approval=await one(db,'SELECT document FROM axi_approvals WHERE proposal_id=? AND proposal_revision=?',(doc['proposal_id'],doc['revision']))
   from franco.action_approvals import evaluate,current
   a=json.loads(approval[0]) if approval else await evaluate(self,db,item,doc,payload)
   await current(self,db,a)
   # Reuse native proposal/grant/head/state authority on this SAME owner tx.
   _,doc,payload=await self.sync(db,lambda con:self.proposals.authorize_execution(con,doc['proposal_id'],self.executor))
   if a['decision']!='approve' or a['action_digest']!=doc['action_digest'] or instant(a['expires_at'])<=self.clock.now() or await one(db,'SELECT 1 FROM axi_approval_revocations WHERE approval_id=?',(a['approval_id'],)):raise TaskError('approval_invalidated')
   company,day,epoch=await self.checks(db,item,payload)
   attempt_number=(await one(db,'SELECT COUNT(*) FROM axi_attempts WHERE action_id=?',(doc['action_id'],)))[0]
   execution={'version':'axi.task.v1','request_id':doc['action_id']+':'+str(attempt_number),'idempotency_key':doc['action_id']+':'+str(attempt_number),'capability':EXECUTE,'purpose':PURPOSE,'input':{'action_id':doc['action_id'],'proposal_id':doc['proposal_id'],'proposal_revision':doc['revision']},'deadline_at':doc['expires_at'],'budget':dict(BUDGET,max_external_actions=1)}
   task=await self.sync(db,lambda con:self.runtime.submit_task(execution,self.executor,db=con))
   if task['state']!='queued':raise TaskError('invalid_transition')
   attempt='attempt_'+uuid4().hex
   prepared=PreparedAction(action_id=doc['action_id'],attempt_id=attempt,action_digest=doc['action_digest'],account_id=self.account,channel='email',recipients=[item['to_email']],serialized_payload_ref=doc['execution_payload_ref'],validation_result='valid',reconciliation_strategy='evidence_lookup')
   await db.execute('INSERT INTO axi_actions VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(action_id) DO UPDATE SET task_id=excluded.task_id,prepared=excluded.prepared',(doc['action_id'],doc['proposal_id'],doc['revision'],task['task_id'],self.executor.caller_id,json.dumps(self.binding),prepared.model_dump_json(),None))
   await db.execute("INSERT INTO axi_attempts VALUES (?,?,'prepared',1,NULL,NULL,NULL,?)",(attempt,doc['action_id'],task['task_id']))
   admission='dispatch_'+attempt
   await db.execute("INSERT INTO account_admissions VALUES (?,?,?,?,'dispatch','claimed',?,?)",(admission,company,item['prospect_id'],epoch,stamp(self.clock.now()+timedelta(seconds=30)),json.dumps({'action_id':doc['action_id'],'attempt_id':attempt})))
   await db.execute("INSERT OR REPLACE INTO franco_send_quota VALUES (?,?,?,'reserved')",(doc['action_id'],self.account,day))
   await db.execute("UPDATE axi_attempts SET state='dispatching',revision=2,permit_ref=? WHERE attempt_id=?",(admission,attempt))
   await db.execute("UPDATE outbox SET status='dispatching',operation_ref=? WHERE id=?",(doc['action_id'],item_id))
   from email.utils import make_msgid
   identity=await CoordinationRepository(db,self.state.owner_id).load('franco.mail_identity',doc['action_id'])
   if not identity:await CoordinationRepository(db,self.state.owner_id).put('franco.mail_identity',doc['action_id'],{'rfc_message_id':make_msgid(domain='example.com'),'provider_message_id':None})
   await db.execute('UPDATE axi_attempts SET lease_until=? WHERE attempt_id=?',(stamp(self.clock.now()+timedelta(seconds=30)),attempt))
   await self.sync(db,lambda con:self.runtime._save(con,self.runtime._row(con,task['task_id']),'waiting',waiting_reason='reconciliation',action_refs=[doc['action_id']]))
   await db.execute("UPDATE axi_steps SET state='waiting',generation=generation+1 WHERE task_id=?",(task['task_id'],))
   await self.events.append(db,company,'dispatch.authorized',{'action_id':doc['action_id'],'attempt_id':attempt,'state':'dispatching'})
   return {'attempt_id':attempt,'action_id':doc['action_id'],'state':'dispatching'},dict(item)
 async def action_digest(self,action_id):
  async with self.state.read_snapshot() as db:
   row=await one(db,'SELECT prepared FROM axi_actions WHERE action_id=?',(action_id,))
   return json.loads(row[0])['action_digest']
 async def execute(self,item_id,expected_revision,*,retry_failed=False):
  attempt,item=await self.authorize(item_id,expected_revision,retry_failed=retry_failed)
  if item is None:return attempt
  try:
   rollout=getattr(self.state,'coordination_rollout',None)
   if rollout:rollout.guard_send(self.account,self.executor.caller_id,coordinated=False)
   fence=getattr(self.state,'dispatch_fence',None)
   if fence and not fence.acquire(attempt['action_id'],attempt['attempt_id'],(await self.action_digest(attempt['action_id']))):
    from franco.integrations.mail_provider import SendResult
    return await self.record(attempt,'unknown',SendResult(False,outcome='unknown',evidence_ref='executor:external-dispatch-fence'))
   kwargs={'thread_ref':item['thread_ref'],'in_reply_to':item['in_reply_to']}
   compliance=getattr(self.config,'compliance',None)
   if item['kind']=='sequence' and compliance and 'headers' in inspect.signature(self._provider.send_email).parameters:kwargs['headers']=unsubscribe_headers(compliance,self.config.persona)
   async with self.state.transaction() as db:identity=await CoordinationRepository(db,self.state.owner_id).load('franco.mail_identity',attempt['action_id'])
   if 'headers' in inspect.signature(self._provider.send_email).parameters:kwargs['headers']={**kwargs.get('headers',{}),'Message-ID':identity[1]['rfc_message_id']}
   # Legacy negative ports remain uncertain, never automatic retry evidence.
   result=await self._provider.send_email(item['to_email'],item['subject'],item['body'],**kwargs)
   outcome=result.certainty()
  except Exception:result=None;outcome='unknown'
  return await self.record(attempt,outcome,result)
 async def record(self,attempt,outcome,result=None):
  async with self.state.transaction() as db:
   old=await one(db,'SELECT * FROM axi_attempts WHERE attempt_id=?',(attempt['attempt_id'],))
   if old['state'] in {'accepted','failed'}:
    prior=json.loads(old['receipt'] or '{}')
    if old['state']!={'accepted':'accepted','definite_rejection':'failed','unknown':'delivery_unknown'}[outcome] or prior.get('provider_message_id')!=(getattr(result,'provider_message_id','') or None) or prior.get('provider_evidence_ref')!=getattr(result,'evidence_ref',None):raise TaskError('receipt_conflict')
    return dict(old)
   action=await one(db,'SELECT * FROM axi_actions WHERE action_id=?',(old['action_id'],));payload=json.loads((await one(db,'SELECT payload FROM axi_proposals WHERE proposal_id=? AND revision=?',(action['proposal_id'],action['proposal_revision'])))[0])
   state={'accepted':'accepted','definite_rejection':'failed','unknown':'delivery_unknown'}[outcome]
   receipt={'action_id':old['action_id'],'attempt_id':old['attempt_id'],'receipt_revision':old['revision']+1,'state':state,'executor_id':self.executor.caller_id,'connector_account_id':self.account,'provider':self._provider.name,'provider_message_id':getattr(result,'provider_message_id','') or None,'provider_thread_id':getattr(result,'thread_ref','') or None,'provider_evidence_ref':getattr(result,'evidence_ref',None),'observed_at':stamp(self.clock.now()),'acceptance_level':'submission_accepted' if outcome=='accepted' else 'none' if outcome=='definite_rejection' else 'unknown','reconciliation_required':outcome=='unknown','error':TaskError('delivery_unresolved',recovery='reconcile').wire() if outcome=='unknown' else TaskError('provider_rejected',recovery='replan').wire() if outcome=='definite_rejection' else None}
   DispatchReceipt.model_validate(receipt)
   await db.execute('UPDATE axi_attempts SET state=?,revision=?,receipt=? WHERE attempt_id=?',(state,receipt['receipt_revision'],json.dumps(receipt),old['attempt_id']))
   await db.execute("UPDATE outbox SET status=?,sent_at=?,message_id=?,thread_ref=?,error=? WHERE id=?",('sent' if outcome=='accepted' else state,stamp(self.clock.now()) if outcome=='accepted' else None,getattr(result,'message_id','') or '',getattr(result,'thread_ref','') or '', 'reconciliation required' if outcome=='unknown' else getattr(result,'error','')[:100] if outcome=='definite_rejection' else '',payload['outbox_id']))
   identity=await CoordinationRepository(db,self.state.owner_id).load('franco.mail_identity',old['action_id'])
   if identity and getattr(result,'provider_message_id',''):
    await CoordinationRepository(db,self.state.owner_id).put('franco.mail_identity',old['action_id'],dict(identity[1],provider_message_id=result.provider_message_id),expected_revision=identity[0])
   if outcome!='unknown':await db.execute("UPDATE account_admissions SET state='settled' WHERE admission_id=?",(old['permit_ref'],))
   await db.execute('UPDATE franco_send_quota SET state=? WHERE action_id=?',('consumed' if outcome=='accepted' else 'released' if outcome=='definite_rejection' else 'reserved',old['action_id']))
   if outcome=='accepted':await self.project(db,payload)
   def save_task(con):
    task=self.runtime._row(con,old['task_id'])
    if json.loads(task['snapshot'])['state'] in {'completed','failed','cancelled','expired'}:return
    if outcome=='accepted':self.runtime._save(con,task,'completed',result={'receipt':receipt},result_validity='current',action_refs=[old['action_id']])
    elif outcome=='unknown':self.runtime._save(con,task,'waiting',waiting_reason='reconciliation',action_refs=[old['action_id']])
    else:self.runtime._save(con,task,'failed',error=TaskError('provider_rejected').wire(),action_refs=[old['action_id']])
    con.execute('UPDATE axi_steps SET state=?,generation=generation+1 WHERE task_id=?',('completed' if outcome=='accepted' else 'waiting' if outcome=='unknown' else 'failed',old['task_id']))
   await self.sync(db,save_task)
   await self.events.append(db,payload['company_id'],'dispatch.observed',{'action_id':old['action_id'],'attempt_id':old['attempt_id'],'state':state},event_id='dispatch_'+old['attempt_id']+'_'+state)
   return receipt
 async def project(self,db,payload):
  await db.execute("UPDATE prospects SET status='contacted' WHERE id=? AND status IN ('new','queued')",(payload['prospect_id'],))
  item=await one(db,'SELECT * FROM outbox WHERE id=?',(payload['outbox_id'],))
  if item['kind']=='reply' and item['conversation_id']:
   convo=await one(db,'SELECT thread_json FROM conversations WHERE id=?',(item['conversation_id'],))
   if convo:
    thread=json.loads(convo[0] or '[]');thread.append({'sender':'franco','content':item['body'],'timestamp':stamp(self.clock.now())});await db.execute('UPDATE conversations SET thread_json=? WHERE id=?',(json.dumps(thread),item['conversation_id']))
  if item['kind']=='sequence' and item['seq_day'] and getattr(self.config,'outreach',None):
   from franco.outreach import local_date,add_business_days,send_at_utc
   o=self.config.outreach;day=local_date(self.clock.now().replace(tzinfo=None),o.timezone)
   for later in await rows(db,"SELECT * FROM outbox WHERE campaign_id=? AND prospect_id=? AND step>? AND status IN ('pending_review','approved')",(item['campaign_id'],item['prospect_id'],item['step'])):
    gap=later['seq_day']-item['seq_day']
    if gap>0:await db.execute('UPDATE outbox SET send_at=? WHERE id=?',(send_at_utc(add_business_days(day,gap),o.send_hour,o.timezone),later['id']))

 async def reconcile(self,action_id):
  await self.initialize()
  async with self.state.transaction() as db:
   action=await one(db,'SELECT * FROM axi_actions WHERE action_id=?',(action_id,))
   self.policy.active_grant(self.executor)
   if not action or json.loads(action['connection'])!=self.binding or action['executor_id']!=self.executor.caller_id:raise PermissionError('Current maintenance mailbox binding required')
   a=await one(db,"SELECT * FROM axi_attempts WHERE action_id=? ORDER BY rowid DESC LIMIT 1",(action_id,))
   if not a:raise TaskError('inaccessible_object',status=404)
   if a['state'] not in {'dispatching','delivery_unknown'}:return dict(a)
   if a['state']=='dispatching' and a['lease_until'] and instant(a['lease_until'])>self.clock.now():return {'state':'dispatching','safe_next_action':'wait_for_current_attempt'}
   identity=await CoordinationRepository(db,self.state.owner_id).load('franco.mail_identity',action_id)
  result=None
  try:
   if hasattr(self._provider,'reconcile'):result=await self._provider.reconcile(**identity[1])
  except Exception:pass
  return await self.record(dict(a),result.certainty() if result else 'unknown',result)
