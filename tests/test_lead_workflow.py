import asyncio,json
from types import SimpleNamespace
import httpx
import pytest
from gortex_axi.http.client import NativeClient
from franco.leads.synthetic import build_gateway,build_franco,plan_input,TOKEN,BUDGET
from franco.leads.fixtures import request
from franco.agents.scout import Scout

async def finish(client,body):
    snapshot=await client.submit_task(body)
    for _ in range(300):
        snapshot=await client.get_task(snapshot['task_id'])
        if snapshot['state'] in {'completed','failed','cancelled'}:return snapshot
        await asyncio.sleep(.01)
    raise AssertionError(snapshot)


@pytest.mark.asyncio
async def test_native_workflow_mixed_cohort_recovery_and_promotion_marker(tmp_path):
    gateway,gapp,gop,journal=build_gateway(tmp_path/'gateway')
    service,app,p,op=await build_franco(tmp_path/'franco.db','http://127.0.0.1:8762',transport=httpx.ASGITransport(app=gapp))
    async with gapp.router.lifespan_context(gapp),app.router.lifespan_context(app):
        client=NativeClient('http://127.0.0.1:8764',TOKEN,transport=httpx.ASGITransport(app=app))
        planned=await finish(client,request('franco.plan_lead_list.v1',plan_input()));assert planned['state']=='completed',planned
        body=request('franco.build_lead_list.v1',{'list_id':'list-a','plan_revision':1});body['budget']=BUDGET
        built=await finish(client,body);assert built['state']=='completed',built
        read=await service.leads.get(p,{'list_id':'list-a','plan_revision':1},'research')
        assert {x['candidate_id']:x['disposition'] for x in read['company_fit']}=={'company:account-a':'fit','company:account-b':'rejected','company:account-c':'unknown'},read['stages']
        assert len(read['people'])==2 and {v['disposition'] for v in read['verification']}=={'verified','risky'}
        assert read['opener'] and read['opener_quality']
        before=journal.counts();replay=await finish(client,dict(body,request_id='new-transport'));assert replay['task_id']==built['task_id'] and before==journal.counts()
        selected={'list_id':'list-a','plan_revision':1,'selected':[{'candidate_id':read['people'][0]['candidate_id'],'revision':read['people'][0]['revision']}]}
        promoted=await service.leads.promote(p,selected,'research');record=await service.state.get_prospect(promoted['promotions'][0]['prospect_id'])
        assert record.campaign_admission=='research_only'
        async with service.state.transaction() as db:await db.execute('UPDATE prospects SET score=999,status=\'new\' WHERE id=?',(record.id,))
        assert await service.state.get_prospects_by_status('new')==[] and not await service.state.campaign_eligible(record.id)
        assert await service.state.get_outbox()==[]
        assert journal.counts()['operations']=={'search':1,'people':1,'verify':2,'news':1}
        assert journal.counts()['synthetic_usd_micros']==50
        with gateway.runtime.transaction() as tx:assert len(tx.execute('SELECT * FROM gateway_calls').fetchall())==5
        async with service.state.transaction() as db:
            assert not await db.execute_fetchall("SELECT name FROM sqlite_master WHERE name='gateway_calls'")
            assert not await db.execute_fetchall('SELECT * FROM axi_actions')


@pytest.mark.asyncio
@pytest.mark.parametrize('source',['hunter','known_companies','linkedin','profile_search','company_discovery','hiring_boards'])
async def test_every_scout_source_stages_without_ambient_enrichment(tmp_path,source):
    from tests.coordination_helpers import setup
    state,*_=await setup(tmp_path/'owner.db')
    scout=object.__new__(Scout);scout.state=state
    assert await getattr(scout,'_prospect_via_'+source)()==0
    async with state.transaction() as db:
        rows=await db.execute_fetchall("SELECT payload FROM axi_records WHERE namespace='franco.research_intake_sources'")
        assert len(rows)==1 and json.loads(rows[0][0])['admission']=='research_only'


@pytest.mark.asyncio
async def test_imports_are_non_executable_and_defer_unqualified_verification(tmp_path):
    from tests.test_importer import account_row,CAMPAIGNS
    from franco.importer import import_accounts,import_contacts
    from tests.coordination_helpers import setup
    state,*_=await setup(tmp_path/'owner.db');called=[]
    async def verify(email):called.append(email);raise AssertionError('No paid work before qualification')
    result=await import_accounts(state,[account_row(1,email_status='')],CAMPAIGNS,verify=verify)
    assert result.imported and called==[]
    record=await state.get_prospect_by_email('dana1@co1.com');assert record.campaign_admission=='research_only'
    await import_contacts(state,[{'company':'Synthetic Only','domain':'only.example.com'}],verify=verify)
    assert called==[] and await state.get_company_by_domain('only.example.com')
