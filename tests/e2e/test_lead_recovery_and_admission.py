"""Finite synthetic recovery scenarios through the installed native boundary."""
import asyncio,json
from dataclasses import replace
from datetime import timedelta
import httpx,pytest
from gortex_axi.auth import Scope
from gortex_axi.tasks import TaskError
from franco.leads.synthetic import build_gateway,build_franco,plan_input,BUDGET
from franco.leads.fixtures import request
from franco.leads.control import Review
from franco.leads.gateway_client import COMMANDS,PROJECTIONS
from franco.coordination.repository import CoordinationRepository

async def fixture(tmp_path,mode='normal'):
    gateway,app,operator,journal=build_gateway(tmp_path/'gateway',mode=mode)
    service,_,peer,owner=await build_franco(tmp_path/'franco.db','http://127.0.0.1:8762',transport=httpx.ASGITransport(app=app))
    await service.leads.plan(peer,plan_input(),'research')
    body=request('franco.build_lead_list.v1',{'list_id':'list-a','plan_revision':1});body['budget']=BUDGET
    task=service.runtime.submit_task(body,peer)
    return gateway,app,operator,journal,service,peer,owner,task

async def complete(service,p,task):
    for _ in range(15):
        result=await service.workflow.run(p,'list-a',1,task['task_id'])
        if result['status']!='partial':return result
        await asyncio.sleep(.03)
    raise AssertionError(result)

@pytest.mark.asyncio
async def test_projection_rebuild_and_actual_writer_sender_selection(tmp_path):
    g,app,op,journal,s,p,owner,parent=await fixture(tmp_path)
    async with app.router.lifespan_context(app):
        await complete(s,p,parent)
        read=await s.leads.get(p,{'list_id':'list-a','plan_revision':1},'research')
        assert len(read['news_relevance'])==2 and all(x['disposition']=='relevant' for x in read['news_relevance'])
        before=journal.counts()
        async with s.state.transaction() as db:
            keys=[r[0] for r in await db.execute_fetchall('SELECT record_id FROM axi_records WHERE namespace=?',(COMMANDS,))]
            await db.execute('DELETE FROM axi_records WHERE namespace=?',(PROJECTIONS,))
        for key in keys:await s.workflow.runner.reconcile(key,p)
        rebuilt=await s.leads.get(p,{'list_id':'list-a','plan_revision':1},'research')
        assert rebuilt['gateway_cost_projections']==read['gateway_cost_projections'] and journal.counts()==before
    selected=read['people'][0]
    value={'list_id':'list-a','plan_revision':1,'selected':[{'candidate_id':selected['candidate_id'],'revision':selected['revision']}]}
    promotion=await s.leads.promote(p,value,'research');pid=promotion['promotions'][0]['prospect_id']
    async with s.state.transaction() as db:await db.execute("UPDATE prospects SET status='new',score=999,email_status='valid' WHERE id=?",(pid,))
    from franco.agents.writer import Writer
    from franco.models.campaign import Campaign,EmailStep
    from tests.phase1_helpers import make_config,make_sender,RecordingProvider
    from tests.test_writer_admission import PausedBrain
    from tests.test_raad import make_config as raad_config
    for mode in ['generated','templates','raad']:
        config=raad_config() if mode=='raad' else make_config()
        if mode=='generated':config.outreach.mode='generated'
        brain=PausedBrain();await Writer(brain,s.state,config).run();assert brain.calls==0
        provider=RecordingProvider();sender=make_sender(s.state,config,provider)
        await sender._stage_campaign_native(Campaign(id='synthetic-'+mode,name='synthetic',prospect_ids=[pid],sequence=[EmailStep(step=1,subject='synthetic',body='synthetic')]))
        await sender._drain_due()
        assert await s.state.get_outbox()==[]
    # Promotion replays must recheck suppression instead of trusting old history.
    await s.state.add_suppression(selected['email'],reason='synthetic owner change')
    assert (await s.leads.promote(p,value,'research'))['promotions'][0]['disposition']=='blocked'

@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['lost','rate','malformed'])
async def test_unknown_charge_cancel_reconcile_and_owner_projection(tmp_path,mode):
    g,app,op,journal,s,p,owner,parent=await fixture(tmp_path,mode)
    async with app.router.lifespan_context(app):
        for _ in range(10):
            result=await s.workflow.run(p,'list-a',1,parent['task_id'])
            if journal.counts()['operations'].get('people') and (mode in {'lost','malformed'} or journal.counts()['operations'].get('verify')):break
            await asyncio.sleep(.02)
        assert result['status']=='partial'
        async with s.state.read_snapshot() as db:keys=[r[0] for r in await db.execute_fetchall('SELECT record_id FROM axi_records WHERE namespace=?',(COMMANDS,))]
        for key in keys:await s.workflow.runner.reconcile(key,p)
        read=await s.leads.get(p,{'list_id':'list-a','plan_revision':1},'research')
        view=await Review(s).snapshot(owner,'list-a',1)
        assert view['research']==read
        unknown=[c for c in read['gateway_cost_projections'] if c['financial'] and c['financial']['unresolved_reason']]
        assert unknown and all(c['financial']['reserved_usd_micros']>0 for c in unknown)
        before=journal.counts()
        s.runtime.request_cancel(parent['task_id'],p)
        async with s.state.transaction() as db:keys=[r[0] for r in await db.execute_fetchall('SELECT record_id FROM axi_records WHERE namespace=?',(COMMANDS,))]
        for key in keys:
            await s.workflow.runner.cancel(key,p)
            for _ in range(2):await s.workflow.runner.reconcile(key,p)
        assert journal.counts()==before
        current=await s.leads.get(p,{'list_id':'list-a','plan_revision':1},'research')
        assert any(c['financial'] and c['financial']['unresolved_reason'] for c in current['gateway_cost_projections'])
        assert await s.state.get_outbox()==[]

@pytest.mark.asyncio
@pytest.mark.parametrize('change',['reject','cancel','expire','scope','revoke'])
async def test_current_changes_between_plan_and_start_fence_dispatch(tmp_path,change):
    g,app,op,journal,s,p,owner,parent=await fixture(tmp_path)
    runner=s.workflow.runner
    key=await runner.prepare(p,parent['task_id'],'list-a',1,'race','serper.company_search','connection-serper',{'query':'synthetic'})
    wait=runner.client.wait;changed=False
    async def race(*args,**kwargs):
        nonlocal changed
        result=await wait(*args,**kwargs)
        if not changed:
            changed=True
            if change=='reject':
                review=Review(s);view=await review.snapshot(owner,'list-a',1)
                await review.decide(owner,'list-a',1,{'expected_digest':view['plan_digest'],'decision':'reject'})
            elif change=='cancel':await runner.cancel(key,p)
            elif change=='revoke':g.connections.revoke(op,'connection-serper')
            elif change=='expire':s.clock.instant+=timedelta(days=30000)
            else:s.policy.grants[p.grant_id]=replace(s.policy.grants[p.grant_id],scope=Scope(resources={'list-a'}))
        return result
    runner.client.wait=race
    async with app.router.lifespan_context(app):
        if change=='revoke':
            remote=await runner.dispatch(key,p);done=await runner.client.wait(remote.task_id)
            assert done.state=='failed'
        elif change=='cancel':assert await runner.dispatch(key,p) is None
        else:
            with pytest.raises((PermissionError,TaskError)):await runner.dispatch(key,p)
    assert journal.counts()['requests']==0
    assert (await runner.load(key))['started']==(change=='revoke')

@pytest.mark.asyncio
async def test_concurrent_gateway_ceiling_and_zero_native_allowance(tmp_path):
    g,app,op,journal,s,p,owner,parent=await fixture(tmp_path)
    g.planner.set_limit(op,'run','list-a',10,1)
    body=request('franco.build_lead_list.v1',{'list_id':'list-a','plan_revision':1});body['idempotency_key']='zero-native'
    with pytest.raises(TaskError,match='budget_exhausted'):s.runtime.submit_task(body,p)
    keys=[await s.workflow.runner.prepare(p,parent['task_id'],'list-a',1,step,'serper.company_search','connection-serper',{'query':'synthetic'}) for step in ['one','two']]
    async with app.router.lifespan_context(app):
        snapshots=await asyncio.gather(*(s.workflow.runner.dispatch(key,p) for key in keys))
        done=await asyncio.gather(*(s.workflow.runner.client.wait(snap.task_id) for snap in snapshots))
        assert sorted(snap.state for snap in done)==['completed','failed']
    assert journal.counts()['requests']==1
    with g.runtime.transaction() as tx:
        assert len(tx.execute('SELECT * FROM gateway_calls').fetchall())==1
        assert json.loads(tx.execute('SELECT financial FROM gateway_calls').fetchone()[0])['calculated_usd_micros']==10
