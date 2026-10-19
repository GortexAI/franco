import asyncio,json,subprocess,sys
from dataclasses import replace
import pytest,pytest_asyncio
from adam.introductions.execution_synthetic import configured
from gortex_gateway.execution import DispatchFence
from gortex_axi.tasks.runtime import TaskError
from franco.coordination.rollout import SHADOW,CutoverEvidence
from franco.coordination.fake_credentials import FakeCredentialAuthority
from franco.coordination.repository import rows

@pytest_asyncio.fixture
async def fixture(tmp_path):
 a,p,op,v,f,app,holder,owner,lane,controls,connection,executor=await configured(tmp_path)
 for actor in [holder,owner]:
  g=f.policy.grants[actor.grant_id];f.policy.grants[g.grant_id]=replace(g,capabilities=g.capabilities|{SHADOW})
 gate=f.configure_rollout('context')
 lane.dispatch_guard=gate.guard_send;lane.dispatch_fence=DispatchFence(tmp_path/'external-dispatch-fence')
 async with app.router.lifespan_context(app):yield a,p,op,v,f,holder,owner,lane,gate,tmp_path

@pytest.mark.asyncio
async def test_read_context_first_shadow_records_prediction_and_never_holds_or_sends(fixture):
 a,p,op,v,f,holder,owner,lane,gate,path=fixture
 assert (await f.context.inspect(holder,'account-a'))['context_status']=='clear'
 assert gate.availability('franco.reserve_account.v1')=='configured'
 with pytest.raises(TaskError):gate.guard_send('sender','owner-executor')
 gate.configure(owner,'shadow')
 entry=f.registry._entries[SHADOW]
 from gortex_axi.contracts import input_model
 value=await entry.handler(input_model(SHADOW).model_validate({'company_id':'account-a'}),holder)
 assert value['predicted_admission'] and value['actual_activity']=='clear'
 async with f.state.transaction() as db:await db.execute("UPDATE prospects SET status='contacted' WHERE id='prospect-a'")
 value=await entry.handler(input_model(SHADOW).model_validate({'company_id':'account-a'}),holder)
 assert not value['predicted_admission'] and value['actual_activity']=='active'
 async with f.state.read_snapshot() as db:
  assert len(await rows(db,"SELECT * FROM axi_records WHERE namespace='franco.shadow_decisions'"))==2
  assert await rows(db,'SELECT * FROM account_reservations')==[]
 assert not (path/'fake-provider.db').exists()

@pytest.mark.asyncio
async def test_peer_cannot_advance_stage_and_selected_requires_concrete_inventory(fixture):
 a,p,op,v,f,holder,owner,lane,gate,path=fixture
 with pytest.raises(PermissionError):gate.configure(holder,'selected_execution')
 with pytest.raises(ValueError):gate.configure(owner,'selected_execution')
 assert gate.stage=='context'
 for stage in ['arbitration','reviewed']:
  gate.configure(owner,stage);assert gate.availability('franco.reserve_account.v1')=='authorized'
  with pytest.raises(TaskError):gate.guard_send('sender','owner-executor')
 evidence=CutoverEvidence('sender','owner-executor',('old-sender-pid-fixture',),('public-fake-old',),('fake-provider:credential-retired',),'synthetic_verified')
 gate.configure(owner,'selected_execution',cutover=evidence);gate.guard_send('sender','owner-executor')
 with pytest.raises(PermissionError):gate.guard_send('sender','old-sender')
 gate.configure(owner,'context')
 with pytest.raises(TaskError):gate.guard_send('sender','owner-executor')
 assert gate.availability('franco.record_action_receipt.v1')=='authorized'
 assert gate.availability('franco.reconcile_dispatch.v1')=='authorized'

@pytest.mark.asyncio
async def test_independent_old_sender_process_loses_fake_credential_even_ignoring_owner_db(fixture):
 *_,path=fixture;authority=FakeCredentialAuthority(path/'outside-owner-credential-authority.db')
 authority.issue('public-fake-old','sender','old-sender');authority.issue('public-fake-new','sender','owner-executor');authority.retire('public-fake-old')
 code='''import sys,json
from franco.coordination.fake_credentials import FakeCredentialAuthority
try:FakeCredentialAuthority(sys.argv[1]).authorize('public-fake-old','sender','old-sender')
except PermissionError:print(json.dumps({'old_sender_send_access':False,'owner_database_opened':False}));sys.exit(0)
sys.exit(9)
'''
 result=await asyncio.to_thread(subprocess.run,[sys.executable,'-c',code,str(path/'outside-owner-credential-authority.db')],capture_output=True,text=True,timeout=10)
 assert result.returncode==0,result.stderr;assert json.loads(result.stdout)['old_sender_send_access'] is False
 authority.authorize('public-fake-new','sender','owner-executor')

@pytest.mark.asyncio
async def test_external_fence_survives_new_instance_and_rollout_pause(fixture):
 *_,gate,path=fixture
 fence=DispatchFence(path/'external-dispatch-fence');assert fence.acquire('action','attempt','digest')
 another=DispatchFence(path/'external-dispatch-fence');assert not another.acquire('action','other-attempt','other-digest')
 assert another.exists('action')

@pytest.mark.asyncio
async def test_shadow_is_real_native_local_write_and_reserved_work_is_unavailable(fixture):
 a,p,op,v,f,holder,owner,lane,gate,path=fixture
 gate.configure(owner,'shadow')
 request=dict(f.registry._entries[SHADOW].request_example,input={'company_id':'account-a'},deadline_at='2026-10-18T12:01:00Z')
 task=f.runtime.submit_task(request,holder)
 from gortex_axi.workers import Worker
 for _ in range(100):
  result=f.runtime.get_task(task['task_id'],holder)
  if result['state']=='completed':break
  await Worker(f.runtime,'shadow-evaluation').run_once()
  await asyncio.sleep(0)
 assert result['state']=='completed',result
 assert result['result']['predicted_admission']
 with pytest.raises(TaskError):await lane.execute('not-an-action')
 assert not (path/'fake-provider.db').exists()
