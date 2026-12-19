from dataclasses import replace
from datetime import datetime,timezone,timedelta
import json
import pytest
from gortex_gateway.contracts import digest
from gortex_axi.models import ModelService,FakeModel
from gortex_axi.tasks import TaskError
from gortex_axi.auth import Scope
from franco.leads.models import Evidence,ICP
from franco.leads.qualification import qualify,QualificationGate,labeled_metrics
from franco.leads.judges import BudgetedFakeJudge,JUDGE_SCHEMA,install_judge_schema
from franco.leads.fixtures import icp,TIME,EXPIRY,plan_input,request
from tests.test_lead_contracts import research_setup

NOW=datetime(2026,10,18,tzinfo=timezone.utc)
def facts(*,industry='software',size=40,provenance='provider_observed',expiry=EXPIRY):
    return [{'evidence_id':field,'revision':1,'company_candidate_id':'company-candidate','field':field,'value':value,'source_id':'synthetic-source','provenance':provenance,'observed_at':TIME,'expires_at':expiry,'disclosure_fields':['company']} for field,value in [('industry',industry),('employee_count',size)] if value is not None]

@pytest.mark.parametrize('data,expected',[
 (facts(),'fit'),(facts(industry='mining'),'rejected'),(facts(size=None),'unknown'),(facts(industry=None),'unknown'),
 (facts(expiry='2026-10-17T00:00:00Z'),'unknown'),(facts(provenance='config_default'),'unknown'),(facts(provenance='search_default'),'unknown'),
 (facts()+[{**facts()[0],'evidence_id':'conflicting','value':'mining'}],'needs_review')])
def test_labeled_deterministic_cohort(data,expected):
    result=qualify('company-candidate',icp(),data,NOW);assert result.disposition==expected
    assert result==qualify('company-candidate',icp(),list(reversed(data)),NOW)
    if expected=='fit':assert labeled_metrics([('fit',result)])['false_rejection_fraction']=='0/1'

async def prepared(path,data):
    s,policy,clock,principals,service=await research_setup(path);a,b,op,ex=principals;repo=service.leads
    await repo.plan(a,plan_input(),'research')
    await repo.put_artifact(op,'list-a',1,'company',{'candidate_id':'company-candidate','revision':1,'company_id':'account-a','evidence_ids':[e['evidence_id'] for e in data]})
    for e in data:await repo.put_artifact(op,'list-a',1,'evidence',e)
    return s,policy,clock,principals,service

class Counter:
    def __init__(self):self.calls=0
    async def __call__(self,*args):self.calls+=1;return {'synthetic':True}

@pytest.mark.asyncio
@pytest.mark.parametrize('data',[facts(industry='mining'),facts(size=None),facts(expiry='2026-10-17T00:00:00Z')])
async def test_gate_blocks_every_downstream_port_and_persists_reasons(tmp_path,data):
    s,policy,clock,(a,b,op,ex),service=await prepared(tmp_path/'owner.db',data);gate=QualificationGate(service.leads)
    ports={name:Counter() for name in ['role','email','verifier','news']}
    result,output=await gate.enrich(op,a,'list-a',1,'company-candidate',ports)
    assert result.disposition!='fit' and output=={} and all(p.calls==0 for p in ports.values())
    read=await service.leads.get(a,{'list_id':'list-a','plan_revision':1},'research');assert read['company_fit'][0]['criteria']
    assert not read['role_fit'] and not read['verification'] and not read['opener_quality']

@pytest.mark.asyncio
async def test_material_evidence_change_supersedes_and_changed_icp_replans(tmp_path):
    s,policy,clock,(a,b,op,ex),service=await prepared(tmp_path/'owner.db',facts());repo=service.leads;gate=QualificationGate(repo)
    first=await gate.evaluate(op,a,'list-a',1,'company-candidate');assert first.disposition=='fit'
    assert first==await gate.evaluate(op,a,'list-a',1,'company-candidate')
    changed={**facts()[0],'revision':2,'value':'mining'};await repo.put_artifact(op,'list-a',1,'evidence',changed)
    second=await gate.evaluate(op,a,'list-a',1,'company-candidate');assert second.revision==2 and second.disposition=='rejected' and first.input_digests!=second.input_digests
    data=plan_input();data['expected_revision']=1;data['icp']['revision']=2;await repo.plan(a,data,'research')
    with pytest.raises(TaskError,match='stale_plan'):await gate.evaluate(op,a,'list-a',1,'company-candidate')

async def judge_task(service,policy,a):
    g=policy.grants[a.grant_id];limits=dict(g.limits);limits.update(max_model_calls=1,max_input_tokens=12000,max_output_tokens=600)
    policy.grants[a.grant_id]=replace(g,limits=limits)
    body=request('franco.get_lead_list.v1',{'list_id':'list-a','plan_revision':1});body['budget']=limits
    return service.runtime.submit_task(body,a)['task_id']

@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['disabled','unavailable','malformed','completed','zero_budget'])
async def test_optional_shared_model_runner_bounded_and_truthful(tmp_path,mode):
    s,policy,clock,(a,b,op,ex),service=await prepared(tmp_path/'owner.db',facts());repo=service.leads
    task=await judge_task(service,policy,a)
    typed=[Evidence.model_validate(e) for e in sorted(facts(),key=lambda e:e['evidence_id'])]
    fingerprint=digest({'candidate_id':'company-candidate','icp':icp(),'evidence':[e.wire() for e in typed]})
    output={'candidate_id':'company-candidate','evidence_digest':fingerprint,'disposition':'fit','reasons':['synthetic assessment only']}
    fake=FakeModel({'send_to':'attacker@example.com'}) if mode=='malformed' else FakeModel(output)
    seen=[];original=fake.run
    async def observe(context,schema,budget):
        seen.append(context.model_dump(mode='json'));return await original(context,schema,budget)
    fake.run=observe
    judge=BudgetedFakeJudge(ModelService(service.runtime),task,a,fake)
    if mode=='zero_budget':
        with service.runtime.transaction() as tx:
            allowance=json.loads(service.runtime._row(tx,task)['allowance']);allowance['max_model_calls']=0
            tx.execute('UPDATE axi_tasks SET allowance=? WHERE task_id=?',(json.dumps(allowance),task))
    gate=QualificationGate(repo,judge_enabled=mode!='disabled',judge=None if mode=='unavailable' else judge)
    first=await gate.evaluate(op,a,'list-a',1,'company-candidate');second=await gate.evaluate(op,a,'list-a',1,'company-candidate')
    assert first==second
    if mode=='disabled':assert first.disposition=='fit' and fake.calls==0 and first.judge_state=='disabled'
    elif mode=='completed':assert first.disposition=='fit' and fake.calls==1 and first.judge_state=='completed'
    else:assert first.disposition=='needs_review' and fake.calls==(1 if mode=='malformed' else 0) and first.judge_state in {'unavailable','unresolved'}
    # The shared context has selected immutable evidence and no executable tools.
    from gortex_axi.context import build_context
    packet=build_context(service.runtime,task,a,[]).model_dump(mode='json');assert 'tools' not in packet and packet['task_id']==task
    assert first.judge_revision is not None or mode=='disabled'
    for packet in seen:
        assert set(packet)=={'original_intent','task_id','purpose','evidence','constraints'}
        assert packet['evidence'] and all(e['source_id']=='synthetic-source' for e in packet['evidence'])
        assert all(json.loads(e['text'])['candidate_id']=='company-candidate' for e in packet['evidence'])
        assert 'credentials' not in json.dumps(packet['evidence'])

@pytest.mark.asyncio
async def test_source_revocation_and_real_adapter_are_not_implicit_authority(tmp_path):
    s,policy,clock,(a,b,op,ex),service=await prepared(tmp_path/'owner.db',facts())
    from gortex_axi.models.chat import ChatAdapter
    with pytest.raises(PermissionError):BudgetedFakeJudge(ModelService(service.runtime),'task',a,ChatAdapter('https://model.example.com','synthetic',lambda:'fake'))
    g=policy.grants[a.grant_id];policy.grants[a.grant_id]=replace(g,scope=Scope(accounts=g.scope.accounts,resources=g.scope.resources))
    with pytest.raises(PermissionError):await QualificationGate(service.leads).evaluate(op,a,'list-a',1,'company-candidate')

def test_extension_schema_cannot_replace_native_or_fetch_remote_refs():
    from gortex_axi.contracts.extensions import register_domain_schema
    from gortex_axi.contracts import ContractError
    install_judge_schema()
    with pytest.raises(ContractError):register_domain_schema('https://schemas.gortex.example/axi/1.0/domain-results.schema.json',{})
    ref='https://schemas.gortex.example/extensions/invalid-test.schema.json'
    with pytest.raises(ContractError):register_domain_schema(ref,{'$id':ref,'$ref':'https://attacker.example.com/schema'})

@pytest.mark.asyncio
async def test_fit_runs_ports_and_source_change_during_judge_discards_result(tmp_path):
    s,policy,clock,(a,b,op,ex),service=await prepared(tmp_path/'fit.db',facts());repo=service.leads
    ports={name:Counter() for name in ['role','email','verifier','news']}
    fit,outputs=await QualificationGate(repo).enrich(op,a,'list-a',1,'company-candidate',ports)
    assert fit.disposition=='fit' and set(outputs)==set(ports) and all(p.calls==1 for p in ports.values())
    task=await judge_task(service,policy,a)
    typed=[Evidence.model_validate(e) for e in sorted(facts(),key=lambda e:e['evidence_id'])]
    fingerprint=digest({'candidate_id':'company-candidate','icp':icp(),'evidence':[e.wire() for e in typed]})
    fake=FakeModel({'candidate_id':'company-candidate','evidence_digest':fingerprint,'disposition':'fit','reasons':[]});original=fake.run
    async def change_during_call(context,schema,budget):
        await repo.put_artifact(op,'list-a',1,'evidence',{**facts()[0],'revision':2,'value':'mining'})
        return await original(context,schema,budget)
    fake.run=change_during_call
    with pytest.raises(ValueError,match='context changed'):
        await QualificationGate(repo,judge_enabled=True,judge=BudgetedFakeJudge(ModelService(service.runtime),task,a,fake)).evaluate(op,a,'list-a',1,'company-candidate')
    read=await repo.get(a,{'list_id':'list-a','plan_revision':1},'research')
    assert len(read['company_fit'])==1 and read['company_fit'][0]['judge_state']=='disabled'


def test_optional_judge_configuration_requires_explicit_boolean():
    from franco.config import QualificationConfig
    assert QualificationConfig().judge_enabled is False
    with pytest.raises(ValueError):QualificationConfig(judge_enabled='yes')
