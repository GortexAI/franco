import asyncio,json,sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import timedelta
import httpx,pytest,pytest_asyncio
from gortex_axi.auth import Scope,TokenAuthenticator
from gortex_axi.http.client import NativeClient
from gortex_axi.tasks.runtime import TaskError,stamp
from adam.introductions.execution_synthetic import configured
from adam.introductions.validate import decide
from franco.workflows.warm_intro import WarmIntroductions,START,PURPOSE,ZERO,RESOLVE,READ,PREPARE,GET,EXECUTE


@pytest_asyncio.fixture
async def fixture(tmp_path):
    a,p,op,value,f,fapp,holder,owner,lane,controls,connection,executor=await configured(tmp_path)
    grant=f.policy.grants[owner.grant_id]
    f.policy.grants[owner.grant_id]=replace(grant,capabilities=grant.capabilities|{START,RESOLVE,READ,PREPARE,GET,EXECUTE},effects=grant.effects|{'external_action'},scope=Scope(accounts={'account-a','sender'},sources={'one'}),limits=dict(grant.limits,max_child_calls=64,max_external_actions=1))
    aapp=a.application(TokenAuthenticator({'public-fake-adam-workflow':p,'public-fake-adam-owner':op}))
    client=NativeClient('http://127.0.0.1:8763','public-fake-adam-workflow',transport=httpx.ASGITransport(app=aapp))
    worker=f.configure_warm_workflows(client,sender_account_id='sender',source_ids={'one'},remote_caller_id=p.caller_id)
    fclient=NativeClient('http://127.0.0.1:8762','public-fake-franco-owner',transport=httpx.ASGITransport(app=fapp))
    async with fapp.router.lifespan_context(fapp),aapp.router.lifespan_context(aapp):
        yield a,p,op,f,holder,owner,worker,fclient,tmp_path,client


async def start(fixture,*,calls=64,mission='mission'):
    a,p,op,f,holder,owner,w,client,path,peer=fixture
    request=dict(version='axi.task.v1',request_id=mission,idempotency_key=mission,capability=START,purpose=PURPOSE,input=dict(company_id='account-a',prospect_id='prospect-a',mission_id=mission,goal='Discuss synthetic research'),deadline_at=stamp(a.clock.now()+timedelta(minutes=30)),budget=dict(ZERO,max_child_calls=calls,max_depth=3,max_external_actions=1))
    task=await client.submit_task(request)
    for _ in range(200):
        task=await client.get_task(task['task_id'])
        if task['state'] in {'completed','failed'}:break
        await asyncio.sleep(.01)
    assert task['state']=='completed',json.dumps(task)
    return task['result']['workflow_id'],request


async def until(fixture,key,phase):
    a,p,op,f,holder,owner,w,client,path,peer=fixture
    for _ in range(300):
        await w.tick(key);doc=await w.get(owner,key)
        if doc['phase']==phase:return doc
        if doc.get('waiting_reason')=='execution_failed':await w.advance(doc)
        await asyncio.sleep(.01)
    raise AssertionError(doc)


def effects(path):
    db=path/'fake-provider.db'
    if not db.exists():return 0
    with closing(sqlite3.connect(db)) as con:return con.execute('SELECT COUNT(*) FROM provider_requests').fetchone()[0]


@pytest.mark.asyncio
async def test_selected_workflow_owner_review_restart_graph_and_one_effect(fixture):
    a,p,op,f,holder,owner,w,client,path,peer=fixture
    key,request=await start(fixture);doc=await until(fixture,key,'owner_review')
    assert effects(path)==0 and doc['waiting_reason']=='owner_review'
    before=[(c['step_ref'],c['allocation_ref'],c['child_task_id']) for c in doc['children']]
    restarted=WarmIntroductions(f,peer,sender_account_id='sender',source_ids={'one'},remote_caller_id=p.caller_id)
    await restarted.tick(key);current=await restarted.get(owner,key)
    current_refs=[(c['step_ref'],c['allocation_ref'],c['child_task_id']) for c in current['children']]
    assert set(before)<=set(current_refs)
    await restarted.tick(key)
    assert [(c['step_ref'],c['allocation_ref'],c['child_task_id']) for c in (await restarted.get(owner,key))['children']]==current_refs
    proposal=current['proposal']
    await decide(a.introductions,op,proposal['proposal_id'],dict(expected_revision=proposal['revision'],action_digest=proposal['action_digest'],decision='approve'))
    doc=await until(fixture,key,'outcomes');assert effects(path)==1 and doc['business_status']=='introduction_requested'
    assert (await f.context.inspect(holder,'account-a'))['reservation']['state']=='pinned'
    for _ in range(3):await restarted.tick(key)
    assert effects(path)==1
    replay=await client.submit_task(request);assert replay['replayed']
    with pytest.raises(AssertionError) as error:await start(fixture,mission='other mission')
    assert 'account_active' in str(error.value)


@pytest.mark.asyncio
async def test_unavailable_and_native_budget_waits_are_explicit(fixture):
    a,p,op,f,holder,owner,w,client,path,peer=fixture
    key,_=await start(fixture,calls=0)
    await w.tick(key);doc=await w.get(owner,key)
    assert doc['waiting_reason']=='budget_exhausted' and effects(path)==0


@pytest.mark.asyncio
async def test_transport_outage_retains_same_native_request_for_recovery(fixture):
    a,p,op,f,holder,owner,w,client,path,peer=fixture
    key,_=await start(fixture);transport=peer.transport
    def down(request):raise httpx.ConnectError('Synthetic Adam unavailable')
    peer.transport=httpx.MockTransport(down)
    await w.tick(key);doc=await w.get(owner,key);assert doc['waiting_reason']=='adam_unavailable'
    peer.transport=transport
    doc=await until(fixture,key,'owner_review');assert effects(path)==0
    assert len({x['allocation_ref'] for x in doc['children']})==len(doc['children'])


@pytest.mark.asyncio
async def test_expired_approval_creates_new_review_with_same_mission_and_no_reused_authority(fixture):
    a,p,op,f,holder,owner,w,client,path,peer=fixture
    key,_=await start(fixture);first=await until(fixture,key,'owner_review');old=first['proposal']
    a.clock.instant+=timedelta(seconds=121)
    await w.tick(key)
    second=await until(fixture,key,'owner_review')
    assert second['generation']==1 and second['selection']['mission_id']==first['selection']['mission_id']
    assert second['proposal']['proposal_id']!=old['proposal_id'] and second['proposal']['state']=='awaiting_approval'
    assert effects(path)==0


@pytest.mark.asyncio
async def test_research_only_is_not_implicitly_enrolled_for_handoff(fixture):
    a,p,op,f,holder,owner,w,client,path,peer=fixture
    async with f.state.transaction() as db:await db.execute("UPDATE prospects SET campaign_admission='research_only'")
    with pytest.raises(AssertionError) as error:await start(fixture)
    assert 'campaign_enrollment_required' in str(error.value)
    assert effects(path)==0


@pytest.mark.asyncio
async def test_no_known_route_completes_research_without_reservation_or_send(fixture):
    from adam.models import Batch,Person
    a,p,op,f,holder,owner,w,client,path,peer=fixture
    a.store.import_batch('one',Batch('email',(Person('self','Owner'),Person('isolated','Synthetic Isolated',identities={'email':'isolated@a.example.com'})),(),{}))
    async with f.state.transaction() as db:await db.execute("UPDATE prospects SET email='isolated@a.example.com' WHERE id='prospect-a'")
    await f.context.configure_fixture_coverage(owner,'account-a',ttl_seconds=600)
    key,_=await start(fixture);doc=await until(fixture,key,'complete')
    assert doc['business_status']=='no_known_route' and doc['reservation_id'] is None and effects(path)==0


@pytest.mark.asyncio
async def test_workflow_qualifying_reply_releases_ownership_without_clearing_independent_stop(fixture):
    from adam.introductions.execution_synthetic import ingest_reply
    a,p,op,f,holder,owner,w,client,path,peer=fixture
    key,_=await start(fixture);doc=await until(fixture,key,'owner_review');proposal=doc['proposal']
    await decide(a.introductions,op,proposal['proposal_id'],dict(expected_revision=proposal['revision'],action_digest=proposal['action_digest'],decision='approve'))
    doc=await until(fixture,key,'outcomes');assert await ingest_reply(a,f,doc['proposal']['action_id'])
    # Maintenance of an existing hold does not gain another effect allowance or
    # stop when the original workflow's new-work deadline expires.
    a.clock.instant+=timedelta(minutes=6)
    doc=await until(fixture,key,'complete')
    assert doc['business_status']=='reply_observed' and effects(path)==1
    assert (await f.context.inspect(holder,'account-a'))['context_status']=='blocked'
