import json,pytest
from tests.test_dispatch import fixture,Provider
from franco.dispatch import Dispatch
from franco.coordination.repository import one
from gortex_axi.tasks import TaskError

@pytest.mark.asyncio
async def test_policy_exact_decision_then_disable_before_dispatch(fixture):
 s,c,p,d,i=fixture
 await s.set_autopilot('on');await s.update_outbox_item(i,subject='A changed question')
 row=await s.get_outbox_item(i);doc=await d.prepare(i)
 from franco.action_approvals import evaluate
 async with s.transaction() as db:
  current=await one(db,'SELECT * FROM outbox WHERE id=?',(i,));a=await evaluate(d,db,current,doc,await d.payload(db,current))
 assert a['authority_class']=='campaign_policy' and a['policy_evidence']['action_class']=='franco_campaign'
 await s.set_autopilot('off')
 with pytest.raises(TaskError,match='campaign_policy_changed'):await d.execute(i,row['revision'])
 assert p.calls==0
@pytest.mark.asyncio
async def test_policy_can_execute_exact_ordinary_action(fixture):
 s,c,p,d,i=fixture;await s.set_autopilot('on');await s.update_outbox_item(i,body=(await s.get_outbox_item(i))['body']+' Thanks.')
 # Policy admission remains limited to staged approved ordinary rows.
 async with s.transaction() as db:await db.execute("UPDATE outbox SET status='approved' WHERE id=?",(i,))
 result=await d.execute(i,(await s.get_outbox_item(i))['revision']);assert result['state']=='accepted' and p.calls==1
@pytest.mark.asyncio
async def test_bulk_and_autopilot_cannot_approve_introduction_or_order(fixture):
 s,c,p,d,i=fixture;await s.set_autopilot('on')
 for kind in ['introduction','platform_order']:
  await s.add_outbox_item(prospect_id='p',to_email='person@a.example.com',subject='Excluded',body='Synthetic',send_at='2020-01-01T00:00:00',kind=kind,step=10 if kind=='introduction' else 11)
 assert await s.approve_outbox(config=c,campaign_policy=True)==0
 rows=await s.get_outbox(status='pending_review');assert len(rows)==2
 for row in rows:
  with pytest.raises(PermissionError):await d.prepare(row['id'])
@pytest.mark.asyncio
async def test_edits_invalidate_and_stale_or_executing_edits_fail(fixture):
 s,c,p,d,i=fixture;old=await s.get_outbox_item(i);await s.update_outbox_item(i,expected_revision=old['revision'],subject='Changed exact subject')
 with pytest.raises(TaskError):await s.update_outbox_item(i,expected_revision=old['revision'],body='Stale edit')
 row=await s.get_outbox_item(i);assert row['status']=='pending_review'
 with pytest.raises(TaskError):await d.execute(i,row['revision'])
 await d.approve(i,row['revision']);await d.authorize(i,row['revision'])
 with pytest.raises(TaskError):await s.update_outbox_item(i,expected_revision=row['revision'],body='Too late')
@pytest.mark.asyncio
async def test_recipient_mailbox_and_policy_change_require_new_exact_review(fixture):
 s,c,p,d,i=fixture;old=await d.prepare(i);c.persona.email='another@example.com';other=Dispatch(s,c,p);new=await other.prepare(i);assert new['action_digest']!=old['action_digest']
 with pytest.raises(TaskError):await other.execute(i,(await s.get_outbox_item(i))['revision'])
 assert p.calls==0

@pytest.mark.asyncio
@pytest.mark.parametrize('change',['invalidated','owner_grant_revoked','executor_grant_revoked'])
async def test_native_proposal_state_and_current_authority_are_required(fixture,change):
 s,c,p,d,i=fixture;doc=await d.prepare(i)
 if change=='invalidated':
  async with s.transaction() as db:await d.sync(db,lambda con:d.proposals.invalidate(doc['proposal_id'],db=con))
 else:
  from dataclasses import replace
  principal=d.owner if change=='owner_grant_revoked' else d.executor
  grant=d.policy.grants[principal.grant_id];d.policy.grants[grant.grant_id]=replace(grant,revoked=True)
 with pytest.raises((TaskError,PermissionError)):await d.execute(i,1)
 assert p.calls==0

@pytest.mark.asyncio
async def test_owner_stale_approval_conflicts_even_when_new_revision_already_approved(fixture):
 s,c,p,d,i=fixture
 await s.update_outbox_item(i,subject='New exact subject')
 await d.approve(i,2)
 with pytest.raises(TaskError,match='revision_conflict'):await s.approve_outbox(i,config=c,expected_revision=1)
