from dataclasses import replace
import json
import httpx
import pytest
from gortex_axi.auth import Scope
from gortex_axi.discovery import Registry,Registration
from gortex_axi.tasks import Runtime,TaskError
from gortex_gateway.offline import build as gateway_build,LoseAdmissionAck
from gortex_gateway.sdk import GatewayClient
from gortex_gateway.contracts.fixtures import authorization as gateway_authorization
from franco.leads.gateway_client import GatewayRunner,COMMANDS,PROJECTIONS
from franco.leads.fixtures import plan_input,authorization,request,examples,BUDGET
from franco.leads.contracts import descriptors
from tests.test_lead_contracts import research_setup


async def integrated(tmp_path,mode='lost'):
    s,policy,clock,(p,b,op,ex),service=await research_setup(tmp_path/'franco.db')
    grant=policy.grants[p.grant_id]
    policy.grants[p.grant_id]=replace(grant,capabilities=grant.capabilities|{'gateway.execute_call.v1'},scope=Scope(accounts={'account-a','account'},resources={'list-a','fixture.company_search'},sources={'synthetic-source'}))
    auth=authorization();auth['connections'][0]['account_id']='account';await service.leads.install_authorization(op,{**auth,'revision':2})
    value=plan_input();value['connections'][0]['account_id']='account';await service.leads.plan(p,value,'research')
    # F-016 tests install a fake native build parent. The real workflow remains
    # unavailable until F-019 supplies its action lane.
    registry=Registry('franco',policy)
    cap=next(d for d in descriptors() if d['name']=='franco.build_lead_list.v1');cap.update(implementation_status='implemented',availability='authorized')
    i,o=examples()[cap['name']]
    registry.register(Registration(cap,lambda v,p:o,request(cap['name'],i),o,scope_resolver=lambda v:Scope(resources={v['list_id']})))
    service.runtime=Runtime(service.runtime.config,registry,clock=clock)
    body=request(cap['name'],i);body['budget']=dict(BUDGET,max_external_actions=3)
    parent=service.runtime.submit_task(body,p)
    g,app,control,gp,gop,gex,provider,wire=gateway_build(tmp_path/'gateway',mode)
    ga=gateway_authorization().wire();ga.update(authorization_id='gateway-auth',run_id='list-a')
    g.planner.create_authorization(gop,ga);g.planner.set_limit(gop,'run','list-a',100,10)
    client=GatewayClient('http://127.0.0.1:8762','public-offline-peer',transport=httpx.ASGITransport(app=app))
    runner=GatewayRunner(service,client,gateway_caller_id='peer')
    return s,p,op,service,parent,g,app,provider,runner


@pytest.mark.asyncio
async def test_native_atomic_intent_and_lost_admission_recovery(tmp_path):
    s,p,op,service,parent,g,app,provider,runner=await integrated(tmp_path)
    async with app.router.lifespan_context(app):
        key=await runner.prepare(p,parent['task_id'],'list-a',1,'search','fixture.company_search','connection',{'query':'synthetic'})
        assert key==await runner.prepare(p,parent['task_id'],'list-a',1,'search','fixture.company_search','connection',{'query':'synthetic'})
        with pytest.raises(TaskError,match='idempotency_conflict'):await runner.prepare(p,parent['task_id'],'list-a',1,'search','fixture.company_search','connection',{'query':'changed'})
        # Prime the free plan, then lose the first execute admission response.
        client=runner.client
        class DropExecute(httpx.AsyncBaseTransport):
            def __init__(self):self.inner=httpx.ASGITransport(app=app);self.once=False
            async def handle_async_request(self,req):
                response=await self.inner.handle_async_request(req)
                if not self.once and req.method=='POST' and b'gateway.execute_call.v1' in req.content:
                    self.once=True;await response.aread();await response.aclose();raise httpx.ReadTimeout('lost native admission ack')
                return response
        runner.client=GatewayClient('http://127.0.0.1:8762','public-offline-peer',transport=DropExecute())
        with pytest.raises(httpx.ReadTimeout):await runner.dispatch(key,p)
        assert (await runner.load(key))['started']
        restarted=GatewayRunner(service,client,gateway_caller_id='peer')
        first=await restarted.dispatch(key,p);again=await restarted.dispatch(key,p);assert first.task_id==again.task_id
        await client.wait(first.task_id)
        projection=await restarted.reconcile(key,p);assert projection['call']['action_id']==(await runner.load(key))['action_id']
        assert projection['call']['financial']['calculated_usd_micros']==10 and projection['pages']
        await restarted.reconcile(key,p)
        assert provider.counts()=={'effects':1,'submissions':1}
    async with s.transaction() as db:
        assert len(await db.execute_fetchall('SELECT * FROM axi_child_allocations'))==1
        assert not await db.execute_fetchall("SELECT name FROM sqlite_master WHERE name='gateway_calls'")
        assert not await db.execute_fetchall('SELECT * FROM outbox')


@pytest.mark.asyncio
async def test_zero_limits_cancellation_and_atomic_rollback(tmp_path):
    s,p,op,service,parent,g,app,provider,runner=await integrated(tmp_path)
    zero=request('franco.build_lead_list.v1',{'list_id':'list-a','plan_revision':1});zero['idempotency_key']='zero'
    with pytest.raises(TaskError,match='budget_exhausted'):service.runtime.submit_task(zero,p)
    with pytest.raises(PermissionError):await runner.prepare(p,parent['task_id'],'list-a',1,'bad','messages.send','connection',{})
    async with s.transaction() as db:
        from franco.coordination.repository import CoordinationRepository
        with pytest.raises(RuntimeError):
            await CoordinationRepository(db,'owner').run_sync(lambda tx: (_ for _ in ()).throw(RuntimeError('rollback')))
    key=await runner.prepare(p,parent['task_id'],'list-a',1,'search','fixture.company_search','connection',{'query':'synthetic'})
    await runner.cancel(key,p)
    async with app.router.lifespan_context(app):assert await runner.dispatch(key,p) is None
    assert provider.counts()['submissions']==0
    async with s.transaction() as db:assert len(await db.execute_fetchall('SELECT * FROM axi_child_allocations'))==1


@pytest.mark.asyncio
async def test_intent_event_failure_rolls_back_native_hold_and_plan_call_bound(tmp_path,monkeypatch):
    from franco.coordination.repository import CoordinationRepository
    s,p,op,service,parent,g,app,provider,runner=await integrated(tmp_path)
    original=CoordinationRepository.append_event
    async def fail(*args):raise RuntimeError('after hold and outbox before owner commit')
    monkeypatch.setattr(CoordinationRepository,'append_event',fail)
    with pytest.raises(RuntimeError):await runner.prepare(p,parent['task_id'],'list-a',1,'first','fixture.company_search','connection',{'query':'synthetic'})
    async with s.transaction() as db:
        assert not await db.execute_fetchall('SELECT * FROM axi_child_allocations')
        assert not await db.execute_fetchall('SELECT * FROM axi_records WHERE namespace=?',(COMMANDS,))
    monkeypatch.setattr(CoordinationRepository,'append_event',original)
    for step in ['first','second']:await runner.prepare(p,parent['task_id'],'list-a',1,step,'fixture.company_search','connection',{'query':'synthetic'})
    with pytest.raises(TaskError,match='budget_exhausted'):await runner.prepare(p,parent['task_id'],'list-a',1,'third','fixture.company_search','connection',{'query':'synthetic'})
    assert provider.counts()['submissions']==0
