import json,pytest
from types import SimpleNamespace
from tests.test_dispatch import fixture
from franco.agents.handler import Handler
from franco.brain import BrainUnavailable
from franco.integrations.mail_provider import InboundBatch,InboundMessage,mailbox_id
from franco.inbox import Inbox
from franco.coordination.repository import one
from gortex_axi.tasks import TaskError

class Brain:
 def __init__(self):self.fail=True;self.calls=0
 def load_skills_for_agent(self,*a):return ''
 def load_prompt(self,*a,**kw):return ''
 async def think(self,*a,**kw):
  self.calls+=1
  if self.fail:raise BrainUnavailable('Synthetic unavailable')
  return 'question' if kw.get('task')=='classify_intent' else 'A synthetic reviewed response.'
class Incoming:
 name='fake'
 def __init__(self,config,message):self.config=config;self.message=message
 def is_configured(self):return True
 async def get_inbound(self,cursor=None,limit=50):return InboundBatch('fake',mailbox_id('fake',self.config.persona.email),[self.message],previous_cursor=cursor,cursor='covered',completeness='complete')
def handler(s,c,msg):
 brain=Brain();h=Handler(brain,s,c,SimpleNamespace(instantly_api_key=''));h.provider=Incoming(c,msg);h.skills='';return h,brain
@pytest.mark.asyncio
async def test_stop_before_model_failure_is_resumable_one_conversation_draft_events(fixture):
 s,c,p,d,i=fixture;h,b=handler(s,c,InboundMessage('reply-1','person@a.example.com',subject='Re: Research',body='Can you explain the synthetic research?'))
 assert not await h._run_native();assert (await s.get_prospect('p')).status=='replied';assert (await s.get_outbox_item(i))['status']=='cancelled'
 async with s.transaction() as db:
  assert (await one(db,"SELECT stop_reason FROM account_controls WHERE company_id='a'"))[0]=='account_reply_observed'
  assert (await one(db,'SELECT COUNT(*) FROM conversations'))[0]==0
 b.fail=False;assert await h._run_native();calls=b.calls;assert await h._run_native();assert b.calls==calls
 async with s.transaction() as db:
  assert (await one(db,'SELECT COUNT(*) FROM conversations'))[0]==1
  assert (await one(db,"SELECT COUNT(*) FROM outbox WHERE kind='reply'"))[0]==1
  assert (await one(db,"SELECT COUNT(*) FROM franco_domain_events WHERE event_type='reply.observed'"))[0]==1
  assert (await one(db,"SELECT COUNT(*) FROM franco_domain_events WHERE event_type='intent.classified'"))[0]==1
@pytest.mark.asyncio
async def test_optout_and_escalation_before_any_generation(fixture):
 s,c,p,d,i=fixture;h,b=handler(s,c,InboundMessage('optout','person@a.example.com',subject='Stop',body='Do not contact me; unsubscribe'))
 assert await h._run_native();assert b.calls==0;assert await s.suppression_for('person@a.example.com');assert (await s.get_prospect('p')).status=='opted_out'
@pytest.mark.asyncio
async def test_atomic_projection_failure_rolls_back_but_safety_survives(fixture):
 s,c,p,d,i=fixture;h,b=handler(s,c,InboundMessage('reply-fault','person@a.example.com',subject='Re: Research',body='Synthetic question'));b.fail=False
 async def fail(db):raise RuntimeError('Synthetic before processing ack commit')
 h.before_reply_commit=fail;assert not await h._run_native()
 async with s.transaction() as db:
  assert (await one(db,'SELECT COUNT(*) FROM conversations'))[0]==0
  assert (await one(db,"SELECT COUNT(*) FROM outbox WHERE kind='reply'"))[0]==0
  assert (await one(db,"SELECT COUNT(*) FROM franco_domain_events WHERE event_type='reply.observed'"))[0]==1
 del h.before_reply_commit;assert await h._run_native()
@pytest.mark.asyncio
async def test_reply_race_stops_new_authorization_but_keeps_inflight_attempt(fixture):
 s,c,p,d,i=fixture;attempt,item=await d.authorize(i,1)
 h,b=handler(s,c,InboundMessage('inflight-reply','person@a.example.com',subject='Wait',body='A synthetic question'));b.fail=True;assert not await h._run_native()
 assert (await s.get_outbox_item(i))['status']=='dispatching'
 async with s.transaction() as db:assert (await one(db,'SELECT state FROM axi_attempts WHERE attempt_id=?',(attempt['attempt_id'],)))[0]=='dispatching'
 assert p.calls==0
@pytest.mark.asyncio
async def test_machine_reply_no_model_no_stop_and_reply_draft_unique_cause(fixture):
 s,c,p,d,i=fixture;h,b=handler(s,c,InboundMessage('ooo','person@a.example.com',subject='Automatic reply',body='Away',headers={'auto-submitted':'auto-replied'}))
 assert await h._run_native();assert b.calls==0;assert (await s.get_prospect('p')).status=='new';assert (await s.get_outbox_item(i))['status']=='approved'
@pytest.mark.asyncio
async def test_generic_model_failure_and_human_reply_fence_a_stale_sender(fixture):
 s,c,p,d,i=fixture;h,b=handler(s,c,InboundMessage('generic-failure','person@a.example.com',subject='A question',body='Please clarify the research'))
 async def generic(*a,**kw):raise RuntimeError('synthetic model failure')
 b.think=generic;assert not await h._run_native()
 with pytest.raises(TaskError):await d.execute(i,1)
 assert p.calls==0
 box=Inbox(s,'fake',d.account);assert len(await box.pending())==1
@pytest.mark.asyncio
async def test_caller_reported_meeting_never_becomes_verified(fixture):
 s,c,p,d,i=fixture;h,b=handler(s,c,InboundMessage('meeting-report','person@a.example.com',subject='Meeting confirmed',body='I booked a meeting for our synthetic discussion.'));b.fail=False
 assert await h._run_native()
 async with s.transaction() as db:
  row=await one(db,"SELECT payload FROM axi_records WHERE namespace='franco.meeting_reports'");assert row
  report=json.loads(row[0]);assert report['kind']=='meeting_reported' and not report['verified']
  assert not await one(db,"SELECT 1 FROM axi_records WHERE namespace='franco.meeting_verified'")
