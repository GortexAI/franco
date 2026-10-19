from datetime import datetime,timezone,timedelta
from dataclasses import replace
import pytest
from gortex_gateway.contracts import digest
from gortex_axi.auth import Scope
from gortex_axi.models import FakeModel,ModelService
from franco.collectors.company_news import NewsDocument,assess_news
from franco.leads.drafting import research_opener,grounded_body,personal_email_instructions,parse_personal_email
from franco.leads.fixtures import authorization,plan_input,TIME,EXPIRY
from tests.test_lead_contracts import research_setup,candidate

NOW=datetime(2026,10,18,tzinfo=timezone.utc)
def article():
    content='Synthetic A opened its new research center.'
    return {'artifact_id':'news-a','revision':1,'company_candidate_id':'company-candidate','company_domain':'a.example.com','company_name':'Synthetic A','url':'https://a.example.com/news','published_at':'2026-10-17T00:00:00Z','observed_at':TIME,'expires_at':EXPIRY,'source_id':'synthetic-source','provenance':'operator_confirmed','identity_evidence_digest':'sha256:'+'1'*64,'content':content,'claim':content,'content_hash':digest({'content':content})}

@pytest.mark.parametrize('change,reason',[
 ({'company_domain':'namesake.example.com'},'namesake_or_wrong_domain'),
 ({'company_name':'Namesake'},'ambiguous_company_name'),
 ({'published_at':None},'missing_publication_date'),
 ({'published_at':'2025-01-01T00:00:00Z'},'stale_publication'),
 ({'published_at':'2027-01-01T00:00:00Z'},'future_publication'),
 ({'provenance':'search_snippet'},'unconfirmed_identity_or_snippet'),
 ({'content':'Changed'},'conflicting_content'),
 ({'claim':'They raised millions'},'unsupported_claim'),
])
def test_news_retains_missing_ambiguous_stale_and_unsupported(change,reason):
    assert assess_news({**article(),**change},company_domain='a.example.com',company_name='Synthetic A',now=NOW,allowed_sources={'synthetic-source'})==reason

@pytest.mark.asyncio
async def test_pure_research_draft_has_no_campaign_outbox_or_prospect_writes(tmp_path):
    s,policy,clock,(p,b,op,ex),service=await research_setup(tmp_path/'owner.db');repo=service.leads
    a=authorization();a['disclosure_fields'].append('news');await repo.install_authorization(op,{**a,'revision':2})
    value=plan_input();value['disclosure_fields'].append('news');await repo.plan(p,value,'research');await candidate(repo,op)
    read=await repo.get(p,{'list_id':'list-a','plan_revision':1},'research')
    document={**article(),'identity_evidence_digest':digest(read['evidence'][0])}
    await repo.put_artifact(op,'list-a',1,'news_document',document)
    async with s.transaction() as db:
        before={t:len(await db.execute_fetchall('SELECT * FROM '+t)) for t in ['prospects','campaigns','outbox','axi_actions','axi_model_calls']}
    result=await research_opener(repo,p,'list-a',1,read['people'][0],[document])
    assert result['draft']['body']==grounded_body('Synthetic',document['claim']) and result['quality']['disposition']=='grounded'
    with pytest.raises(PermissionError):await research_opener(repo,p,'list-a',1,{**read['people'][0],'first_name':'Forged'},[document])
    async with s.transaction() as db:
        assert before=={t:len(await db.execute_fetchall('SELECT * FROM '+t)) for t in before}
    policy.grants[p.grant_id]=replace(policy.grants[p.grant_id],scope=Scope(accounts={'account-a'},resources={'list-a','fixture.company_search'}))
    with pytest.raises(PermissionError):await repo.get(p,{'list_id':'list-a','plan_revision':1},'research')

def test_writer_compatibility_helpers_preserve_bounded_response_and_grounding():
    prompt=personal_email_instructions(['- Company: Synthetic A'])
    assert 'do not invent funding rounds' in prompt and 'Synthetic A' in prompt
    assert parse_personal_email({'subject':' subject ','body':' body '})=={'subject':'subject','body':'body'}
    assert parse_personal_email({'subject':'empty'}) is None


@pytest.mark.asyncio
async def test_fake_model_zero_allowance_bad_output_and_no_free_rewrite(tmp_path):
    from franco.leads.opener_model import run_fake_opener
    from franco.leads.fixtures import request,BUDGET
    from gortex_axi.tasks import TaskError
    s,policy,clock,(p,b,op,ex),service=await research_setup(tmp_path/'owner.db')
    task_input={'list_id':'list-a','plan_revision':1}
    zero=service.runtime.submit_task(request('franco.get_lead_list.v1',task_input),p)
    d=NewsDocument.model_validate(article());person={'first_name':'Synthetic'}
    model=FakeModel({'body':grounded_body('Synthetic',d.claim)})
    with pytest.raises(TaskError,match='budget_exhausted'):await run_fake_opener(ModelService(service.runtime),zero['task_id'],p,model,person,d,0)
    assert model.calls==0
    budget=dict(BUDGET,max_model_calls=1,max_input_tokens=6000,max_output_tokens=300)
    policy.grants[p.grant_id]=replace(policy.grants[p.grant_id],limits=budget)
    def parent(key):
        req=request('franco.get_lead_list.v1',task_input);req.update(idempotency_key=key,budget=budget)
        return service.runtime.submit_task(req,p)
    good=parent('good')
    await run_fake_opener(ModelService(service.runtime),good['task_id'],p,model,person,d,0)
    with pytest.raises(TaskError,match='budget_exhausted'):await run_fake_opener(ModelService(service.runtime),good['task_id'],p,model,person,d,1)
    assert model.calls==1
    bad=parent('bad');untrusted=FakeModel({'body':'We know your ad spend is millions'})
    with pytest.raises(TaskError):await run_fake_opener(ModelService(service.runtime),bad['task_id'],p,untrusted,person,d,0)
    with pytest.raises(ValueError,match='unresolved'):await run_fake_opener(ModelService(service.runtime),bad['task_id'],p,untrusted,person,d,1)
    with pytest.raises(TaskError,match='model_call_unresolved'):await run_fake_opener(ModelService(service.runtime),bad['task_id'],p,untrusted,person,d,0)
    assert untrusted.calls==1


@pytest.mark.asyncio
async def test_extracted_writer_helper_matches_original_preserved_behavior():
    import ast
    from pathlib import Path
    from types import SimpleNamespace
    from franco.agents.writer import Writer
    root=Path(__file__).resolve().parents[2]
    source=Path(__file__).parent/'fixtures/lead_research/legacy_personal_email.py'
    tree=ast.parse(source.read_text())
    original=next(n for n in ast.walk(tree) if isinstance(n,ast.AsyncFunctionDef) and n.name=='_write_personal_email')
    namespace={};exec(compile(ast.Module(body=[original],type_ignores=[]),str(source),'exec'),namespace)
    prompts=[]
    class Brain:
        def load_prompt(self,*args,**kwargs):return 'Synthetic writer rules'
        async def think_json(self,prompt,**kwargs):prompts.append(prompt);return {'subject':' research question ','body':' Grounded test body '}
    async def company(key):return SimpleNamespace(description='Synthetic company facts',tech_stack=['Synthetic tool'],signals=[{'type':'hiring','detail':'observed research role'}])
    person=SimpleNamespace(full_name=lambda:'Synthetic Person',title='Researcher',company='Synthetic A',industry='software',company_id='account-a',personalization_notes='Synthetic observed facts')
    writer=SimpleNamespace(brain=Brain(),state=SimpleNamespace(get_company=company),skills='Synthetic skills',config=SimpleNamespace(product=SimpleNamespace(name='Product',description='Description',key_benefits=['Benefit'],pricing='Unspecified'),persona=SimpleNamespace(name='Owner',company='Owner Company',role='Researcher',tone='plain')))
    before=await namespace['_write_personal_email'](writer,person)
    after=await Writer._write_personal_email(writer,person)
    assert before==after and prompts[0]==prompts[1]
