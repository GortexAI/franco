from dataclasses import replace
from copy import deepcopy
import json
from pathlib import Path
import pytest
import httpx
from gortex_axi.auth import Scope,TokenAuthenticator
from gortex_axi.contracts import input_model,result_model,TaskRequest
from gortex_axi.tasks import TaskError
from gortex_axi.http.client import NativeClient
from gortex_gateway.catalog import Catalog
from gortex_gateway.contracts.fixtures import descriptor
from gortex_gateway.contracts import digest
from franco.agent_service import FrancoService
from franco.leads.contracts import CONTRACTS,install_contracts,descriptors
from franco.leads.fixtures import authorization,plan_input,examples,request,TIME,EXPIRY
from franco.leads.models import ResearchAuthorization
from franco.leads.repository import LeadRepository
from tests.coordination_helpers import setup

async def research_setup(path):
    s,policy,clock,principals,events=await setup(path);a,b,op,ex=principals
    for p in [a,op]:
        g=policy.grants[p.grant_id];policy.grants[p.grant_id]=replace(g,capabilities=g.capabilities|set(CONTRACTS),scope=Scope(accounts=g.scope.accounts,sources={'synthetic-source'},resources={'list-a','fixture.company_search'}))
    catalog=Catalog([descriptor()],installed_adapters=['fixture'])
    service=FrancoService(s,policy,clock,tenant_id='synthetic-tenant',research_catalog=catalog,operation_versions={'fixture.company_search':'1'})
    await service.leads.install_authorization(op,authorization())
    return s,policy,clock,principals,service

async def candidate(repo,op):
    e={'evidence_id':'identity','revision':1,'company_candidate_id':'company-candidate','field':'identity','value':'selected@a.example.com','source_id':'synthetic-source','provenance':'operator_confirmed','observed_at':TIME,'expires_at':EXPIRY,'disclosure_fields':['identity']}
    await repo.put_artifact(op,'list-a',1,'evidence',e)
    await repo.put_artifact(op,'list-a',1,'company',{'candidate_id':'company-candidate','revision':1,'company_id':'account-a','evidence_ids':['identity']})
    await repo.put_artifact(op,'list-a',1,'person',{'candidate_id':'person-candidate','revision':1,'company_candidate_id':'company-candidate','company_id':'account-a','first_name':'Synthetic','last_name':'Selected','title':'Researcher','email':'selected@a.example.com','evidence_digests':[digest(e)],'observed_at':TIME,'expires_at':EXPIRY})

def test_all_contracts_roundtrip_effects_and_strict_negatives():
    install_contracts();caps={c['name']:c for c in descriptors()}
    root=Path(__file__).parents[1]
    for name,(i,o) in examples().items():
        assert TaskRequest.model_validate(request(name,i)).capability==name
        assert input_model(name).model_validate_json(json.dumps(i)).wire()==input_model(name).model_validate(i).wire()
        assert result_model(name).model_validate(o)
        assert caps[name]['effect']==CONTRACTS[name][2]
        assert json.loads((root/'schemas'/(name+'.input.schema.json')).read_text())['properties']==CONTRACTS[name][0].model_json_schema()['properties']
        for extra in [{'owner_id':'forged'},{'tenant_id':'forged'},{'version':'axi.task.v999'}]:
            with pytest.raises(ValueError):input_model(name).model_validate({**i,**extra})
        key='expected_revision' if 'expected_revision' in i else 'plan_revision'
        with pytest.raises(ValueError):input_model(name).model_validate({**i,key:True})
    with pytest.raises(ValueError):ResearchAuthorization.model_validate({**authorization(),'max_calls':True})

@pytest.mark.asyncio
async def test_authority_current_bindings_and_no_hidden_effects(tmp_path):
    s,policy,clock,(a,b,op,ex),service=await research_setup(tmp_path/'owner.db');repo=service.leads
    assert (await repo.plan(a,plan_input(),'research'))['plan']['coverage']=='unknown'
    assert (await repo.get(a,{'list_id':'list-a','plan_revision':1},'research'))['coverage']=='unknown'
    async with s.transaction() as db:
        assert not await db.execute_fetchall('SELECT * FROM axi_actions')
        assert not await db.execute_fetchall('SELECT * FROM axi_model_calls')
    for changed in [{'disclosure_fields':['private_graph']},{'operations':['messages.send']},{'inputs':{'secret':'synthetic'}},{'connections':[{'connection_id':'connection','account_id':'wrong','provider':'fixture','revision':1}]},{'max_calls':4}]:
        with pytest.raises(PermissionError):await repo.plan(a,{**plan_input(),**changed},'research')
    for who in [b,replace(a,owner_id='other-owner')]:
        with pytest.raises(PermissionError):await repo.get(who,{'list_id':'list-a','plan_revision':1},'research')
    for cap in ['adam.execute_intro.v1','franco.enroll_campaign.v1','platform.execute_order.v1','messages.send']:
        with pytest.raises(PermissionError):policy.authorize(a,cap,'research',scope=Scope(),effect='external_action')
    other=LeadRepository(s,policy,clock,'other-tenant')
    with pytest.raises(PermissionError):await other.get(a,{'list_id':'list-a','plan_revision':1},'research')
    await repo.plan(a,{**plan_input(),'expected_revision':1,'icp':{**plan_input()['icp'],'revision':2}},'research')
    with pytest.raises(TaskError,match='stale_plan'):await repo.get(a,{'list_id':'list-a','plan_revision':1},'research')
    auth=authorization();auth.update(revision=2,expires_at='2026-10-17T00:00:00Z');await repo.install_authorization(op,auth)
    with pytest.raises(PermissionError):await repo.get(a,{'list_id':'list-a','plan_revision':2},'research')

@pytest.mark.asyncio
async def test_selected_promotion_stays_nonexecutable_and_durable(tmp_path):
    s,policy,clock,(a,b,op,ex),service=await research_setup(tmp_path/'owner.db');repo=service.leads
    await repo.plan(a,plan_input(),'research');await candidate(repo,op)
    value=examples()['franco.promote_leads.v1'][0]
    with pytest.raises(TaskError):await repo.promote(a,{**value,'selected':[{'candidate_id':'person-candidate','revision':2}]},'research')
    result=await repo.promote(a,value,'research');assert result==await repo.promote(a,value,'research')
    prospect=await s.get_prospect(result['promotions'][0]['prospect_id']);assert prospect.status=='new' and prospect.campaign_admission=='research_only'
    async with s.transaction() as db:await db.execute('UPDATE prospects SET score=999 WHERE id=?',(prospect.id,))
    assert prospect.id not in [x.id for x in await s.get_prospects_by_status('new')]
    assert not await s.campaign_eligible(prospect.id) and await s.get_outbox()==[]
    read=await repo.get(a,{'list_id':'list-a','plan_revision':1},'research');assert read['people'] and read['promotions'] and read['evidence']
    await s.init_db();assert (await s.get_prospect(prospect.id)).campaign_admission=='research_only'

@pytest.mark.asyncio
async def test_native_service_plan_get_and_planned_build(tmp_path):
    s,policy,clock,(a,b,op,ex),service=await research_setup(tmp_path/'owner.db')
    app=service.application(TokenAuthenticator({'synthetic':a}))
    from tests.test_agent_service import call
    async with app.router.lifespan_context(app):
        client=NativeClient('http://127.0.0.1:8764','synthetic',transport=httpx.ASGITransport(app=app))
        async def run(name,value,key):
            body=request(name,value);body.update(request_id=key,idempotency_key=key)
            snap=await client.submit_task(body)
            import asyncio
            for _ in range(100):
                snap=await client.get_task(snap['task_id'])
                if snap['state'] in {'completed','failed'}:return snap
                await asyncio.sleep(.01)
            raise AssertionError(snap)
        plan=await run('franco.plan_lead_list.v1',plan_input(),'plan');assert plan['state']=='completed'
        read=await run('franco.get_lead_list.v1',{'list_id':'list-a','plan_revision':1},'get');assert read['result']['coverage']=='unknown'
        with pytest.raises(TaskError):await run('franco.build_lead_list.v1',{'list_id':'list-a','plan_revision':1},'build')
