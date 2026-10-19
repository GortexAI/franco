from dataclasses import replace
from types import SimpleNamespace
import json
import httpx
import pytest
from gortex_axi.auth import TokenAuthenticator,Scope
from gortex_axi.http.client import NativeClient
from gortex_axi.tasks import TaskError
from franco.leads.control import Review,create_research_control_app
from franco.leads.cli import run
from franco.leads.fixtures import plan_input
from tests.test_lead_contracts import research_setup,candidate

@pytest.mark.asyncio
async def test_native_owner_cli_view_exact_digest_and_bounded_exports(tmp_path):
    s,policy,clock,(p,b,op,ex),service=await research_setup(tmp_path/'owner.db')
    await service.leads.plan(p,plan_input(),'research');await candidate(service.leads,op)
    app=create_research_control_app(service,TokenAuthenticator({'owner':op,'worker':p}))
    transport=httpx.ASGITransport(app=app)
    owner=NativeClient('http://127.0.0.1:8765','owner',transport=transport)
    worker=NativeClient('http://127.0.0.1:8765','worker',transport=transport)
    path='/control/research/v1/lists/list-a/1'
    with pytest.raises(TaskError):await worker._request('GET',path)
    view=await run(SimpleNamespace(command='review',list_id='list-a',revision=1),owner)
    agent=await service.leads.get(p,{'list_id':'list-a','plan_revision':1},'research')
    assert view['research']==agent and view['model_budget']['amount'] is None
    assert view['adam_handoff']['status']=='unavailable' and view['full_operations_dashboard']['status']=='unavailable'
    with pytest.raises(TaskError,match='stale_plan'):await owner._request('POST',path+'/decision',{'expected_digest':'sha256:'+'0'*64,'decision':'approve'})
    await owner._request('POST',path+'/decision',{'expected_digest':view['plan_digest'],'decision':'approve'})
    export=await run(SimpleNamespace(command='export',list_id='list-a',revision=1,format='csv',fields='candidate_id,email,admission,verification'),owner)
    ref=export['resource_ref'];assert ref.startswith('research_export_') and '/' not in ref
    resource=await run(SimpleNamespace(command='resource',resource_ref=ref),owner)
    assert 'selected@a.example.com' in resource['content'] and 'research_only' in resource['content']
    for bad in [{'format':'json','fields':['credential_ref']},{'format':'csv','fields':['email'],'path':'/tmp/forged.csv'}]:
        with pytest.raises(TaskError):await owner._request('POST',path+'/exports',bad)
    policy.grants[op.grant_id]=replace(policy.grants[op.grant_id],scope=Scope(accounts={'account-a'},resources={'list-a','fixture.company_search'}))
    with pytest.raises(TaskError):await owner._request('GET','/control/research/v1/resources/'+ref)

@pytest.mark.asyncio
async def test_current_scoped_pagination_and_cross_tenant_deny(tmp_path):
    s,policy,clock,(p,b,op,ex),service=await research_setup(tmp_path/'owner.db')
    await service.leads.plan(p,plan_input(),'research');await candidate(service.leads,op)
    full=await service.leads.get(p,{'list_id':'list-a','plan_revision':1},'research')
    page=await service.leads.get(p,{'list_id':'list-a','plan_revision':1,'offset':0,'limit':1},'research')
    assert page['people']==full['people'][:1]
    with pytest.raises(PermissionError):await service.leads.get(b,{'list_id':'list-a','plan_revision':1,'offset':0,'limit':1},'research')
    from franco.leads.repository import LeadRepository
    other=LeadRepository(s,policy,clock,'different-tenant')
    with pytest.raises(PermissionError):await other.get(p,{'list_id':'list-a','plan_revision':1},'research')

@pytest.mark.asyncio
async def test_explicit_owner_rejection_denies_new_execution_but_keeps_review(tmp_path):
    s,policy,clock,(p,b,op,ex),service=await research_setup(tmp_path/'owner.db')
    await service.leads.plan(p,plan_input(),'research')
    review=Review(service);view=await review.snapshot(op,'list-a',1)
    await review.decide(op,'list-a',1,{'expected_digest':view['plan_digest'],'decision':'reject'})
    assert (await review.snapshot(op,'list-a',1))['owner_decision']['decision']=='reject'
    async with s.transaction() as db:
        plan=await service.leads.current(db,p,'research','list-a',1)
        with pytest.raises(PermissionError):await service.leads.execution_review(db,plan)
