import asyncio,json
from datetime import datetime,timezone,timedelta
import pytest,pytest_asyncio
from franco.dispatch import Dispatch,BUDGET
from franco.state import StateManager
from franco.models.prospect import Prospect
from franco.models.company import Company
from franco.config import FrancoConfig
from franco.integrations.mail_provider import SendResult
from gortex_axi.tasks import TaskError
from franco.coordination.repository import one

class Provider:
 name='fake'
 def __init__(self):self.calls=0;self.pause=None;self.started=asyncio.Event();self.error=False
 def is_configured(self):return True
 async def send_email(self,*args,**kwargs):
  self.calls+=1;self.started.set()
  if self.pause:await self.pause.wait()
  if self.error:raise TimeoutError('synthetic possible submission')
  return SendResult(True,message_id='fake-message',thread_ref='fake-thread')
@pytest_asyncio.fixture
async def fixture(tmp_path):
 state=StateManager(str(tmp_path/'f.db'),owner_id='owner');await state.init_db()
 config=FrancoConfig(persona=dict(name='Owner',company='Synthetic',role='Research',email='owner@example.com',linkedin='',tone='direct'),product=dict(name='Synthetic',description='Research',pricing='',key_benefits=[],objection_responses={}),icp=dict(industries=[],company_size='',titles=[],geography=[]));config.persona.email='owner@example.com';config.channels.email.provider='smtp';config.compliance.postal_address='1 Synthetic Way';config.outreach.preview_accounts=0
 await state.add_company(Company(id='a',name='Synthetic A',domain='a.example.com'))
 await state.add_prospect(Prospect(id='p',company_id='a',first_name='Synthetic',last_name='Person',title='Engineer',email='person@a.example.com',email_status='verified'))
 from franco.outreach import with_footer,build_footer
 item=await state.add_outbox_item(prospect_id='p',to_email='person@a.example.com',subject='A research question',body=with_footer('Would a short discussion be useful?',build_footer(config.compliance,config.persona)),kind='sequence',provider='fake',send_at='2020-01-01T00:00:00')
 provider=Provider();d=Dispatch(state,config,provider)
 from franco.inbox import Inbox
 from franco.integrations.mail_provider import InboundBatch
 await Inbox(state,'fake',d.account).ingest(InboundBatch('fake',d.account,completeness='complete'))
 doc=await d.prepare(item);row=await state.get_outbox_item(item);await d.approve(item,row['revision'],expected_digest=doc['action_digest'])
 return state,config,provider,d,item
@pytest.mark.asyncio
async def test_concurrent_drainers_and_independent_connection_invoke_once(fixture):
 s,c,p,d,i=fixture;row=await s.get_outbox_item(i);other=Dispatch(StateManager(s.db_path,owner_id='owner'),c,p)
 results=await asyncio.gather(d.execute(i,row['revision']),other.execute(i,row['revision']),return_exceptions=True)
 assert p.calls==1;assert any(isinstance(r,dict) and r['state']=='accepted' for r in results)
 assert (await s.get_outbox_item(i))['status']=='sent'
 async with s.transaction() as db:
  assert (await one(db,'SELECT COUNT(*) FROM axi_actions'))[0]==1
  assert (await one(db,'SELECT COUNT(*) FROM axi_attempts'))[0]==1
@pytest.mark.asyncio
@pytest.mark.parametrize('change',['kill','suppression','identity','edit','hold'])
async def test_final_checks_after_due_list_read(fixture,change):
 s,c,p,d,i=fixture;stale=await s.get_outbox_item(i)
 if change=='kill':await s.set_setting('sending_paused','synthetic')
 if change=='suppression':await s.add_suppression('person@a.example.com',reason='synthetic')
 if change=='identity':
  async with s.transaction() as db:await db.execute("UPDATE prospects SET email='other@example.com' WHERE id='p'")
 if change=='edit':await s.update_outbox_item(i,body='Changed synthetic body')
 if change=='hold':
  async with s.transaction() as db:await db.execute("INSERT OR REPLACE INTO account_controls(company_id,reservation_id) VALUES ('a','held-fixture')")
 with pytest.raises((TaskError,PermissionError)):await d.execute(i,stale['revision'])
 assert p.calls==0
@pytest.mark.asyncio
async def test_quota_reservation_counts_inflight_and_unknown(fixture):
 s,c,p,d,i=fixture;c.channels.email.max_daily_sends=1
 # Config is a material dependency, so obtain a new exact approval.
 doc=await d.prepare(i);await d.approve(i,(await s.get_outbox_item(i))['revision'],expected_digest=doc['action_digest'])
 p.error=True;receipt=await d.execute(i,(await s.get_outbox_item(i))['revision']);assert receipt['state']=='delivery_unknown'
 await s.add_company(Company(id='b',name='Synthetic B',domain='b.example.com'));await s.add_prospect(Prospect(id='p2',company_id='b',first_name='Synthetic',last_name='Two',title='Engineer',email='two@b.example.com',email_status='verified'))
 row=await s.get_outbox_item(i);i2=await s.add_outbox_item(prospect_id='p2',to_email='two@b.example.com',subject=row['subject'],body=row['body'],provider='fake',send_at='2020-01-01T00:00:00');await d.approve(i2,1)
 with pytest.raises(TaskError,match='quota_exhausted'):await d.execute(i2,1)
 assert p.calls==1
@pytest.mark.asyncio
async def test_crash_after_authorization_pins_and_never_resubmits(fixture):
 s,c,p,d,i=fixture;row=await s.get_outbox_item(i);attempt,item=await d.authorize(i,row['revision']);assert attempt['state']=='dispatching' and item
 restarted=Dispatch(StateManager(s.db_path,owner_id='owner'),c,p);result=await restarted.execute(i,row['revision']);assert result['state']=='dispatching';assert p.calls==0
 async with s.transaction() as db:assert (await one(db,"SELECT COUNT(*) FROM account_admissions WHERE kind='dispatch' AND state='claimed'"))[0]==1
@pytest.mark.asyncio
async def test_native_external_action_zero_allowance_denies_io(fixture):
 from dataclasses import replace
 s,c,p,d,i=fixture;g=d.policy.grants[d.executor.grant_id];d.policy.grants[g.grant_id]=replace(g,limits=dict(BUDGET,max_external_actions=0))
 with pytest.raises(TaskError):await d.execute(i,(await s.get_outbox_item(i))['revision'])
 assert p.calls==0
