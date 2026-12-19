"""Resumable research composition over native tasks and gateway references."""
from datetime import timedelta
import json
from gortex_axi.tasks.runtime import TaskError,stamp,instant
from gortex_gateway.contracts import digest
from franco.coordination.repository import one,CoordinationRepository
from .gateway_client import GatewayRunner
from .providers import ResearchProviders,verification_disposition
from .qualification import QualificationGate
from .drafting import research_opener


class LeadWorkflow:
    def __init__(self,service,client,operator,*,gateway_caller_id,connections,verifier='reoon.email_verify'):
        self.service=service;self.repo=service.leads;self.operator=operator
        self.runner=GatewayRunner(service,client,gateway_caller_id=gateway_caller_id)
        self.connections=dict(connections);self.verifier=verifier

    def bind_legacy_sources(self,principal,list_id,revision):
        """Server-only binding of all staged sources to one bounded native run."""
        async def route(source):
            import asyncio
            from .fixtures import request
            self.repo.native(principal,'franco.build_lead_list.v1','research',list_id)
            body=request('franco.build_lead_list.v1',{'list_id':list_id,'plan_revision':revision})
            body.update(idempotency_key='source-build:'+digest({'list':list_id,'revision':revision})[7:],budget=dict(self.service.policy.active_grant(principal).limits))
            await asyncio.to_thread(self.service.runtime.submit_task,body,principal)
        self.service.state.research_source_router=route

    async def save(self,principal,list_id,revision,kind,document):
        # Every owner write rechecks the actual caller and current plan/facts.
        read=await self.repo.get(principal,{'list_id':list_id,'plan_revision':revision},'research')
        key='artifact_id' if 'artifact_id' in document else 'candidate_id' if 'candidate_id' in document else 'evidence_id' if 'evidence_id' in document else 'stage_id'
        plural={'company':'companies','person':'people','stage':'stages'}.get(kind,kind)
        previous=next((x for x in read[plural] if x[key]==document[key]),None)
        if previous:
            stable=lambda x:{k:v for k,v in x.items() if k not in {'revision','observed_at','expires_at'}}
            if stable(previous)==stable(document):return previous
            document={**document,'revision':previous['revision']+1}
        expected={'plan':read['plan'],'evidence':read['evidence'],'companies':read['companies']}
        return (await self.repo.put_artifact(self.operator,list_id,revision,kind,document,expected_context=expected,principal=principal)).wire()

    async def run(self,principal,list_id,revision,task_id):
        read=await self.repo.get(principal,{'list_id':list_id,'plan_revision':revision},'research')
        providers=ResearchProviders(self.runner,principal,task_id,list_id,revision,self.connections)
        plan=read['plan'];now=stamp(self.service.clock.now());expires=min(plan['expires_at'],stamp(self.service.clock.now()+timedelta(days=1)))
        pending=False;needs_review=False
        async def stage(key,name,state,reason,actions=(),artifacts=()):
            if not actions:
                current=await self.repo.get(principal,{'list_id':list_id,'plan_revision':revision},'research')
                actions=next((x['gateway_actions'] for x in current['stages'] if x['stage_id']==key),())
            return await self.save(principal,list_id,revision,'stage',{'stage_id':key,'revision':1,'stage':name,'state':state,'artifact_ids':list(artifacts),'gateway_actions':list(actions),'reasons':[reason]})
        async def acquire(key,name,operation,arguments,guard_candidate=None):
            nonlocal pending,needs_review
            if guard_candidate is not None:
                current_fit=await QualificationGate(self.repo).evaluate(self.operator,principal,list_id,revision,guard_candidate)
                if current_fit.disposition!='fit':
                    needs_review=True;await stage(key,name,'needs_review','current_company_qualification_changed');return None
            try:result=await providers.acquire(key,operation,arguments)
            except (TaskError,PermissionError) as error:
                needs_review=True;await stage(key,name,'needs_review',error.code if isinstance(error,TaskError) else 'current_authority_denied');return None
            if result.gateway_reference:await stage(key,name,'completed' if result.coverage=='complete' else 'pending',result.outcome,actions=[result.gateway_reference])
            if result.coverage in {'pending','partial','unknown'} and result.outcome not in {'unavailable','insufficient_coverage'}:
                pending=True;await stage(key,name,'pending',result.outcome);return None
            if result.outcome in {'unavailable','insufficient_coverage'} or result.coverage!='complete':
                needs_review=True;await stage(key,name,'unavailable',result.reason or result.outcome);return None
            return result
        # Search is candidate acquisition, not proof of the ICP filters. Existing
        # authorized company facts are qualified before contact work as well.
        if 'serper.company_search' in plan['operations']:
            result=await acquire('search','company_search','serper.company_search',{'query':plan['inputs'].get('query','synthetic')})
            if result is not None:
                for row in result.records:
                    company=await self.service.state.get_company_by_domain(row['domain'])
                    if company is None or company.id not in self.service.policy.active_grant(principal).scope.accounts:
                        needs_review=True;continue # no inferred account/source authority
                    await self.save(principal,list_id,revision,'company',{'candidate_id':'company:'+company.id,'revision':1,'company_id':company.id,'evidence_ids':[],'admission':'research_only'})
                    async with self.service.state.transaction() as db:
                        enrolled=await CoordinationRepository(db,self.service.state.owner_id).load('franco.research_observed_companies',company.id)
                    if enrolled:
                        for kind in ['evidence','news_document']:
                            for fact in enrolled[1][kind]:
                                if fact['source_id'] not in self.service.policy.active_grant(principal).scope.sources:continue
                                if kind=='evidence' and not set(fact['disclosure_fields'])<=set(plan['disclosure_fields']):continue
                                await self.save(principal,list_id,revision,kind,fact)
                await stage('search','company_search','completed','SERP candidates only; mandatory company facts require observed evidence')
        read=await self.repo.get(principal,{'list_id':list_id,'plan_revision':revision},'research')
        for company in read['companies']:
            assessment=await QualificationGate(self.repo).evaluate(self.operator,principal,list_id,revision,company['candidate_id'])
            await stage('qualification:'+company['candidate_id'],'qualification','completed' if assessment.disposition in {'fit','rejected'} else 'needs_review',assessment.disposition,artifacts=[assessment.artifact_id])
            if assessment.disposition!='fit':needs_review|=assessment.disposition!='rejected';continue
            account=await self.service.state.get_company(company['company_id'])
            contacts=await acquire('people:'+company['candidate_id'],'role','hunter.domain_people',{'domain':account.domain},company['candidate_id'])
            if contacts is None:continue
            for contact in contacts.records:
                observed=contacts.observed_at or now
                contact_expires=min(expires,stamp(instant(observed)+timedelta(days=1)))
                if contact['domain']!=account.domain or contact['email'].rpartition('@')[2]!=account.domain:needs_review=True;continue
                candidate_id='person:'+digest({'company':company['candidate_id'],'email':contact['email']})[7:]
                identity=await self.save(principal,list_id,revision,'evidence',{'evidence_id':'identity:'+candidate_id,'revision':1,'company_candidate_id':company['candidate_id'],'field':'identity','value':contact['email'],'source_id':'gateway:hunter.domain_people','provenance':'provider_observed','observed_at':observed,'expires_at':contact_expires,'disclosure_fields':['domain']})
                person=await self.save(principal,list_id,revision,'person',{'candidate_id':candidate_id,'revision':1,'company_candidate_id':company['candidate_id'],'company_id':company['company_id'],'first_name':contact['first_name'],'last_name':contact['last_name'],'title':contact['title'],'email':contact['email'],'evidence_digests':[digest(identity)],'company_context_digest':digest({'domain':account.domain,'owner':account.owner}),'observed_at':observed,'expires_at':contact_expires,'admission':'research_only'})
                allowed={s.strip().casefold() for s in plan['inputs'].get('roles','Researcher').split(',')}
                role='unknown' if contact['title']=='unknown' else 'fit' if contact['title'].casefold() in allowed else 'rejected'
                await self.save(principal,list_id,revision,'role_fit',{'artifact_id':'role:'+candidate_id,'revision':1,'candidate_id':candidate_id,'input_digests':[digest(identity)],'rubric_revision':'observed-role1','observed_at':now,'expires_at':expires,'reasons':['Observed provider title compared to requested roles; query defaults are not facts'],'kind':'role_fit','disposition':role})
                if role!='fit':needs_review=True;continue
                verified=await acquire('verify:'+candidate_id,'verification',self.verifier,{'email':person['email']},company['candidate_id'])
                if verified is not None and verified.records:
                    verdict=verification_disposition(verified.records[0])
                    await self.save(principal,list_id,revision,'verification',{'artifact_id':'verification:'+candidate_id,'revision':1,'candidate_id':candidate_id,'input_digests':[digest(verified.records[0]),digest(identity)],'rubric_revision':'provider-verdict1','observed_at':verified.observed_at or observed,'expires_at':min(expires,stamp(instant(verified.observed_at or observed)+timedelta(days=1))),'reasons':['Provider verification observation; catch-all remains risky; no consent'],'kind':'verification','disposition':verdict})
                    await stage('verify:'+candidate_id,'verification','completed',verdict)
                if 'serper.company_news' in plan['operations']:
                    news=await acquire('news:'+company['candidate_id'],'news','serper.company_news',{'query':account.domain},company['candidate_id'])
                    if news is not None:await stage('news:'+company['candidate_id'],'news','needs_review','Search snippets alone do not establish a current identity-bound company event')
                current=await self.repo.get(principal,{'list_id':list_id,'plan_revision':revision},'research')
                draft=await research_opener(self.repo,principal,list_id,revision,person,current['news_document'])
                from franco.collectors.company_news import assess_news
                documents=[d for d in current['news_document'] if d['company_candidate_id']==company['candidate_id']]
                identities={digest(e) for e in current['evidence'] if e['company_candidate_id']==company['candidate_id'] and e['field']=='identity' and e['provenance'] in {'operator_confirmed','provider_observed'} and instant(e['observed_at'])<=self.service.clock.now()<instant(e['expires_at'])}
                evaluated=[(d,assess_news(d,company_domain=account.domain,company_name=account.name,now=self.service.clock.now(),allowed_sources=self.service.policy.active_grant(principal).scope.sources) if d['identity_evidence_digest'] in identities else 'unconfirmed_identity') for d in documents]
                relevant=[d for d,outcome in evaluated if outcome=='relevant']
                await self.save(principal,list_id,revision,'news_relevance',{'artifact_id':'news-relevance:'+candidate_id,'revision':1,'candidate_id':candidate_id,'input_digests':[digest(d) for d in documents],'rubric_revision':'identity-bound-event1','observed_at':now,'expires_at':min([expires]+[d['expires_at'] for d in relevant]),'reasons':[outcome for _,outcome in evaluated] or ['No retained article evidence'],'kind':'news_relevance','disposition':'relevant' if relevant else 'unknown'})
                if draft['draft']:
                    await self.save(principal,list_id,revision,'opener',draft['draft']);await self.save(principal,list_id,revision,'opener_quality',draft['quality'])
                    await stage('opener:'+candidate_id,'opener','completed','Pure source-grounded draft; no campaign/outbox state')
                else:await stage('opener:'+candidate_id,'opener','needs_review',draft['reason'])
        current=await self.repo.get(principal,{'list_id':list_id,'plan_revision':revision},'research')
        return {'status':'partial' if pending else 'needs_review' if needs_review else 'reviewable','list_id':list_id,'plan_revision':revision,'stages':current['stages'],'admission':'research_only'}
