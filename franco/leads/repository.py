"""Research writes share Franco's single async owner transaction.

These are references and versioned facts, never provider-money reservations.
Only a current owner control principal may install authority or observed artifacts.
"""
import json
from uuid import uuid4
from gortex_gateway.contracts import digest
from gortex_axi.auth import Scope
from gortex_axi.tasks import TaskError
from gortex_axi.tasks.runtime import instant,stamp
from franco.coordination.repository import one,rows,CoordinationRepository
from franco.events import DomainEvents
from .models import (ResearchAuthorization,LeadPlan,CompanyCandidate,PersonCandidate,Evidence,
    CompanyFit,RoleFit,Verification,NewsRelevance,OpenerQuality,OpenerDraft,StageResult,Promotion)
from .contracts import PlanInput,GetInput,PromoteInput,CONTRACTS

from franco.collectors.company_news import NewsDocument

ARTIFACTS={
 'news_document':NewsDocument,
 'company':CompanyCandidate,'person':PersonCandidate,'evidence':Evidence,
 'company_fit':CompanyFit,'role_fit':RoleFit,'verification':Verification,
 'news_relevance':NewsRelevance,'opener_quality':OpenerQuality,'opener':OpenerDraft,'stage':StageResult,
}

def packed(value):return json.dumps(value,sort_keys=True,separators=(',',':'))

class LeadRepository:
    def __init__(self,state,policy,clock,tenant_id,*,catalog=None,operation_versions=None):
        if not tenant_id or not state.owner_id:raise ValueError('Configured owner and tenant required')
        self.state=state;self.policy=policy;self.clock=clock;self.tenant_id=tenant_id;self.catalog=catalog;self.operation_versions=operation_versions or {}
        self.events=DomainEvents(state,policy,clock)
    def control(self,principal):
        self.policy.authorize_control(principal)
        if principal.owner_id!=self.state.owner_id:raise PermissionError('Owner mismatch')
    def native(self,principal,name,purpose,list_id):
        if principal.owner_id!=self.state.owner_id:raise PermissionError('Owner mismatch')
        return self.policy.authorize(principal,name,purpose,scope=Scope(resources={list_id}),effect=CONTRACTS[name][2])
    def operation_digests(self,principal,operations):
        result={}
        for operation in operations:
            if self.catalog is None or operation not in self.operation_versions:raise TaskError('dependency_unavailable')
            descriptor=self.catalog.describe(self.policy,principal,operation,self.operation_versions[operation])
            if not descriptor.research_only:raise PermissionError('Research operation required')
            result[operation]=digest(descriptor.wire())
        return result
    async def install_authorization(self,operator,value):
        self.control(operator);auth=ResearchAuthorization.model_validate(value)
        if (auth.owner_id,auth.tenant_id)!=(self.state.owner_id,self.tenant_id):raise PermissionError('Owner/tenant binding mismatch')
        if len(set(auth.list_ids))!=len(auth.list_ids):raise ValueError('Duplicate list scope')
        async with self.state.transaction() as db:
            old=await one(db,'SELECT revision,document FROM research_authorizations WHERE authorization_id=?',(auth.authorization_id,))
            if old:
                if old['document']==packed(auth.wire()):return
                if auth.revision!=old['revision']+1:raise TaskError('context_changed')
                await db.execute('UPDATE research_authorizations SET revision=?,document=? WHERE authorization_id=?',(auth.revision,packed(auth.wire()),auth.authorization_id))
            else:
                if auth.revision!=1:raise TaskError('context_changed')
                await db.execute('INSERT INTO research_authorizations VALUES (?,?,?)',(auth.authorization_id,auth.revision,packed(auth.wire())))
    async def enroll_observed_company(self,operator,company_id,evidence,news_documents=()):
        """Explicit owner enrollment of retained facts; query defaults cannot enter."""
        self.control(operator);grant=self.policy.active_grant(operator)
        if company_id not in grant.scope.accounts:raise PermissionError('Account denied')
        facts=[Evidence.model_validate(e) for e in evidence]
        news=[NewsDocument.model_validate(e) for e in news_documents]
        for fact in facts+news:
            if fact.source_id not in grant.scope.sources or fact.provenance not in {'operator_confirmed','provider_observed'} or fact.company_candidate_id!='company:'+company_id:raise PermissionError('Observed fact/source binding denied')
        document={'evidence':[e.wire() for e in facts],'news_document':[e.wire() for e in news]}
        async with self.state.transaction() as db:
            repo=CoordinationRepository(db,self.state.owner_id);old=await repo.load('franco.research_observed_companies',company_id)
            if old and old[1]==document:return
            await repo.put('franco.research_observed_companies',company_id,document,expected_revision=old[0] if old else 0)
    async def authority(self,db,principal,purpose,list_id,auth_id):
        self.policy.active_grant(principal)
        row=await one(db,'SELECT document FROM research_authorizations WHERE authorization_id=?',(auth_id,))
        if not row:raise PermissionError('Research authorization unavailable')
        auth=ResearchAuthorization.model_validate(json.loads(row[0]))
        if auth.revoked or instant(auth.expires_at)<=self.clock.now():raise PermissionError('Research authorization unavailable')
        if (auth.owner_id,auth.tenant_id,auth.caller_id,auth.grant_id,auth.grant_revision,auth.purpose)!=(self.state.owner_id,self.tenant_id,principal.caller_id,principal.grant_id,principal.grant_revision,purpose):raise PermissionError('Research authorization binding mismatch')
        if list_id not in auth.list_ids:raise PermissionError('Research list scope denied')
        return auth
    async def current(self,db,principal,purpose,list_id,revision):
        row=await one(db,'SELECT revision,document FROM research_plans WHERE list_id=? ORDER BY revision DESC LIMIT 1',(list_id,))
        if not row:raise TaskError('inaccessible_object',status=404)
        if row['revision']!=revision:raise TaskError('stale_plan',recovery='refresh_context')
        plan=LeadPlan.model_validate(json.loads(row['document']))
        auth=await self.authority(db,principal,purpose,list_id,plan.authorization_id)
        if self.operation_digests(principal,plan.operations)!=plan.operation_digests:raise TaskError('stale_plan')
        if digest(auth.wire())!=plan.authorization_digest or instant(plan.expires_at)<=self.clock.now():raise TaskError('stale_plan',recovery='refresh_context')
        return plan
    async def execution_review(self,db,plan):
        decision=await CoordinationRepository(db,self.state.owner_id).load('franco.research_owner_decisions',plan.list_id+':'+str(plan.revision))
        prior=await rows(db,"SELECT record_id FROM axi_records WHERE namespace='franco.research_owner_decisions'")
        if not decision and any(row[0].rpartition(':')[0]==plan.list_id for row in prior):raise PermissionError('A new plan revision requires a new exact owner decision')
        if decision and (decision[1]['plan_digest']!=digest(plan.wire()) or decision[1]['decision']!='approve'):raise PermissionError('Exact owner research decision denies execution')
    async def plan(self,principal,value,purpose,operation_key=None):
        value=PlanInput.model_validate(value);self.native(principal,'franco.plan_lead_list.v1',purpose,value.list_id)
        async with self.state.transaction() as db:
            auth=await self.authority(db,principal,purpose,value.list_id,value.authorization_id)
            if not set(value.inputs)<=set(auth.allowed_input_fields) or not set(value.disclosure_fields)<=set(auth.disclosure_fields) or not set(value.operations)<=set(auth.operations) or value.max_calls>auth.max_calls:raise PermissionError('Research authority exceeded')
            allowed={digest(c.wire()) for c in auth.connections}
            if any(digest(c.wire()) not in allowed for c in value.connections):raise PermissionError('Connection binding denied')
            fingerprint=digest({'caller':principal.caller_id,'purpose':purpose,'input':value.wire()})
            key=operation_key or fingerprint;repo=CoordinationRepository(db,self.state.owner_id)
            previous=await repo.load('franco.research_requests',key)
            if previous:
                if previous[1]['fingerprint']!=fingerprint:raise TaskError('idempotency_conflict')
                old=previous[1]['result'];await self.current(db,principal,purpose,value.list_id,old['plan']['revision']);return old
            latest=await one(db,'SELECT MAX(revision) FROM research_plans WHERE list_id=?',(value.list_id,))
            if (latest[0] or 0)!=value.expected_revision:raise TaskError('stale_plan',recovery='refresh_context')
            plan=LeadPlan(list_id=value.list_id,revision=value.expected_revision+1,owner_id=self.state.owner_id,
              tenant_id=self.tenant_id,caller_id=principal.caller_id,purpose=purpose,authorization_id=auth.authorization_id,
              authorization_revision=auth.revision,authorization_digest=digest(auth.wire()),icp=value.icp,
              inputs=value.inputs,disclosure_fields=value.disclosure_fields,operations=value.operations,connections=value.connections,
              max_calls=value.max_calls,gateway_budget_plan_ref=auth.gateway_budget_plan_ref,
              gateway_authorization_ref=auth.gateway_authorization_ref,expires_at=auth.expires_at,operation_digests=self.operation_digests(principal,value.operations))
            await db.execute('INSERT INTO research_plans VALUES (?,?,?)',(plan.list_id,plan.revision,packed(plan.wire())))
            result={'status':'planned','plan':plan.wire(),'execution_available':getattr(self,'execution_available',False)}
            await repo.put('franco.research_requests',key,{'fingerprint':fingerprint,'result':result})
            return result
    async def put_artifact(self,operator,list_id,plan_revision,kind,value,*,expected_context=None,principal=None,purpose='research'):
        self.control(operator);model=ARTIFACTS[kind];artifact=model.model_validate(value)
        artifact_id=getattr(artifact,'artifact_id',None) or getattr(artifact,'candidate_id',None) or getattr(artifact,'evidence_id',None) or getattr(artifact,'stage_id',None)
        async with self.state.transaction() as db:
            row=await one(db,'SELECT revision,document FROM research_plans WHERE list_id=? ORDER BY revision DESC LIMIT 1',(list_id,))
            if not row or row['revision']!=plan_revision:raise TaskError('stale_plan')
            plan=LeadPlan.model_validate(json.loads(row['document']))
            if (plan.owner_id,plan.tenant_id)!=(self.state.owner_id,self.tenant_id) or instant(plan.expires_at)<=self.clock.now():raise PermissionError('Plan unavailable')
            if expected_context is not None:
                self.control(operator)
                current=await self.current(db,principal,purpose,list_id,plan_revision)
                self.native(principal,'franco.get_lead_list.v1',purpose,list_id)
                evidence=await self.artifacts(db,list_id,plan_revision,'evidence')
                self.policy.authorize(principal,'franco.get_lead_list.v1',purpose,scope=Scope(resources={list_id},sources={e.source_id for e in evidence}),effect='read')
                companies=await self.artifacts(db,list_id,plan_revision,'company')
                if current.wire()!=expected_context['plan'] or [e.wire() for e in evidence[:100]]!=expected_context['evidence'] or [c.wire() for c in companies[:100]]!=expected_context['companies']:raise TaskError('context_changed')
            if isinstance(artifact,Evidence) and (not set(artifact.disclosure_fields)<=set(plan.disclosure_fields) or artifact.source_id not in self.policy.active_grant(operator).scope.sources):raise PermissionError('Evidence disclosure/source denied')
            if isinstance(artifact,NewsDocument) and ('news' not in plan.disclosure_fields or artifact.source_id not in self.policy.active_grant(operator).scope.sources):raise PermissionError('News source/disclosure denied')
            if isinstance(artifact,(CompanyCandidate,PersonCandidate)) and artifact.company_id not in self.policy.active_grant(operator).scope.accounts:raise PermissionError('Account scope denied')
            current=await one(db,'SELECT revision,document FROM research_artifacts WHERE list_id=? AND plan_revision=? AND kind=? AND artifact_id=? ORDER BY revision DESC LIMIT 1',(list_id,plan_revision,kind,artifact_id))
            if current and current['document']==packed(artifact.wire()):return artifact
            if artifact.revision!=(current['revision']+1 if current else 1):raise TaskError('context_changed')
            await db.execute('INSERT INTO research_artifacts VALUES (?,?,?,?,?,?)',(list_id,plan_revision,kind,artifact_id,artifact.revision,packed(artifact.wire())))
        return artifact
    async def artifacts(self,db,list_id,revision,kind):
        found=await rows(db,'SELECT a.document FROM research_artifacts a WHERE list_id=? AND plan_revision=? AND kind=? AND revision=(SELECT MAX(b.revision) FROM research_artifacts b WHERE b.list_id=a.list_id AND b.plan_revision=a.plan_revision AND b.kind=a.kind AND b.artifact_id=a.artifact_id) ORDER BY artifact_id LIMIT 101',(list_id,revision,kind))
        return [ARTIFACTS[kind].model_validate(json.loads(r[0])) for r in found]
    async def get(self,principal,value,purpose):
        value=GetInput.model_validate(value);self.native(principal,'franco.get_lead_list.v1',purpose,value.list_id)
        async with self.state.read_snapshot() as db:
            plan=await self.current(db,principal,purpose,value.list_id,value.plan_revision)
            companies=await self.artifacts(db,value.list_id,value.plan_revision,'company');people=await self.artifacts(db,value.list_id,value.plan_revision,'person');stages=await self.artifacts(db,value.list_id,value.plan_revision,'stage')
            promotions=await rows(db,'SELECT document FROM research_promotions WHERE list_id=? AND plan_revision=? ORDER BY candidate_id LIMIT 100',(value.list_id,value.plan_revision))
            extra={kind:await self.artifacts(db,value.list_id,value.plan_revision,kind) for kind in ['evidence','company_fit','role_fit','verification','news_relevance','opener_quality','opener','news_document']}
            self.policy.authorize(principal,'franco.get_lead_list.v1',purpose,scope=Scope(accounts={x.company_id for x in companies+people}|{c.account_id for c in plan.connections},sources={x.source_id for x in extra['evidence']+extra['news_document']},resources={value.list_id}),effect='read')
            costs=[];store=CoordinationRepository(db,self.state.owner_id)
            for command in await rows(db,"SELECT record_id,payload FROM axi_records WHERE namespace='franco.gateway_commands'"):
                document=json.loads(command['payload'])
                if (document['list_id'],document['revision'])!=(value.list_id,value.plan_revision):continue
                projected=await store.load('franco.gateway_projections',command['record_id'])
                call=projected[1]['call'] if projected else None
                costs.append({'action_id':document['action_id'],'attempt_id':call['attempt_id'] if call else None,'operation':document['operation'],'financial':call['financial'] if call else None,'quantity':call['plan']['maximum_units'] if call else None,'price':call['plan']['operation']['price'] if call else None,'source':'gateway_receipt_projection','safe_next_action':'Recover/reconcile the same gateway action; retain uncertain exposure and never automatically replace it'})
            # Coverage reflects materialized stages; unresolved stages stay visible.
            groups={'companies':[x.wire() for x in companies],'people':[x.wire() for x in people],'stages':[x.wire() for x in stages],'promotions':[json.loads(x[0]) for x in promotions],'gateway_cost_projections':costs,**{kind:[x.wire() for x in items] for kind,items in extra.items()}}
            end=value.offset+value.limit
            next_offset=end if end<=100 and any(len(items)>end for items in groups.values()) else None
            return {'status':'retrieved','plan':plan.wire(),'next_offset':next_offset,'coverage':'complete' if stages and all(s.state=='completed' for s in stages) else 'partial' if companies or people or stages else 'unknown',**{k:v[value.offset:end] for k,v in groups.items()}}
    async def promote(self,principal,value,purpose):
        value=PromoteInput.model_validate(value);self.native(principal,'franco.promote_leads.v1',purpose,value.list_id)
        if len({s.candidate_id for s in value.selected})!=len(value.selected):raise ValueError('Unique selection required')
        async with self.state.transaction() as db:
            await self.current(db,principal,purpose,value.list_id,value.plan_revision)
            people={p.candidate_id:p for p in await self.artifacts(db,value.list_id,value.plan_revision,'person')}
            companies={p.candidate_id:p for p in await self.artifacts(db,value.list_id,value.plan_revision,'company')}
            evidence={digest(e.wire()):e for e in await self.artifacts(db,value.list_id,value.plan_revision,'evidence')}
            promoted=[]
            for selection in value.selected:
                def blocked(disposition,reason):
                    return Promotion(candidate_id=selection.candidate_id,candidate_revision=selection.revision,prospect_id=None,disposition=disposition,reasons=[reason]).wire()
                candidate=people.get(selection.candidate_id)
                if not candidate or candidate.revision!=selection.revision:raise TaskError('context_changed')
                if instant(candidate.observed_at)>self.clock.now() or instant(candidate.expires_at)<=self.clock.now() or not candidate.evidence_digests:raise TaskError('identity_stale')
                for ref in candidate.evidence_digests:
                    fact=evidence.get(ref)
                    grant=self.policy.active_grant(principal)
                    if not fact or fact.company_candidate_id!=candidate.company_candidate_id or fact.source_id not in grant.scope.sources or instant(fact.observed_at)>self.clock.now() or instant(fact.expires_at)<=self.clock.now():raise TaskError('identity_stale')
                company=companies.get(candidate.company_candidate_id)
                if not company or company.company_id!=candidate.company_id:raise TaskError('target_account_mismatch')
                self.policy.authorize(principal,'franco.promote_leads.v1',purpose,scope=Scope(accounts={candidate.company_id},resources={value.list_id}),effect='local_write')
                prior=await one(db,'SELECT document FROM research_promotions WHERE list_id=? AND plan_revision=? AND candidate_id=? AND candidate_revision=?',(value.list_id,value.plan_revision,candidate.candidate_id,candidate.revision))
                account=await one(db,'SELECT domain,owner FROM companies WHERE id=?',(candidate.company_id,))
                email=candidate.email.strip().lower();domain=email.rpartition('@')[2]
                if not account or not account[0] or domain!=account[0].lower() or email.count('@')!=1:
                    promoted.append(blocked('needs_review','company_email_identity_conflict'));continue
                context=digest({'domain':account['domain'],'owner':account['owner']})
                if candidate.company_context_digest is not None and candidate.company_context_digest!=context or candidate.company_context_digest is None and account['owner']:
                    promoted.append(blocked('needs_review','business_owner_context_changed'));continue
                control=await one(db,'SELECT reservation_id,stop_reason FROM account_controls WHERE company_id=?',(candidate.company_id,))
                if control and (control[0] or control[1]):
                    promoted.append(blocked('blocked','active_account_coordination'));continue
                suppressed=await one(db,'SELECT 1 FROM suppressions WHERE (kind=\'email\' AND value=?) OR (kind=\'domain\' AND value=?)',(email,domain))
                stopped=await one(db,"SELECT 1 FROM prospects WHERE company_id=? AND status IN ('replied','meeting','closed','lost')",(candidate.company_id,))
                if suppressed or stopped:
                    promoted.append(blocked('blocked','suppression_or_account_stop'));continue
                if prior:promoted.append(json.loads(prior[0]));continue
                existing=await one(db,'SELECT id,company_id,campaign_admission FROM prospects WHERE email=?',(email,))
                if existing:
                    if existing['company_id']==candidate.company_id and existing['campaign_admission']=='research_only':
                        promoted.append(Promotion(candidate_id=candidate.candidate_id,candidate_revision=candidate.revision,prospect_id=existing['id'],disposition='already_present').wire())
                    else:promoted.append(blocked('needs_review','existing_sales_identity_requires_owner_review'))
                    continue
                prospect_id='research_'+uuid4().hex;origin=value.list_id+':'+candidate.candidate_id+':'+str(candidate.revision)
                now=stamp(self.clock.now())
                await db.execute("INSERT INTO prospects(id,company_id,first_name,last_name,email,title,source,status,score,created_at,updated_at,campaign_admission,research_origin) VALUES (?,?,?,?,?,?,?,'new',0,?,?,'research_only',?)",(prospect_id,candidate.company_id,candidate.first_name,candidate.last_name,email,candidate.title,'research',now,now,origin))
                promotion=Promotion(candidate_id=candidate.candidate_id,candidate_revision=candidate.revision,prospect_id=prospect_id).wire()
                await db.execute('INSERT INTO research_promotions VALUES (?,?,?,?,?,?)',(value.list_id,value.plan_revision,candidate.candidate_id,candidate.revision,prospect_id,packed(promotion)))
                await self.events.append(db,candidate.company_id,'research.promoted',{'prospect_id':prospect_id,'disposition':'research_only'})
                promoted.append(promotion)
            return {'status':'reviewed' if any(p.get('disposition') in {'blocked','needs_review'} for p in promoted) else 'promoted','list_id':value.list_id,'plan_revision':value.plan_revision,'promotions':promoted,'campaign_enrolled':False}
