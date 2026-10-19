"""Versioned deterministic company gate before downstream enrichment.

No configuration/search default is treated as an observed company fact. All
research source entry points can compose this gate; legacy source rewiring and
gateway execution are owned by F-019/F-016, not an implicit network fallback.
"""
from datetime import timedelta
from gortex_axi.tasks.runtime import instant,stamp
from gortex_gateway.contracts import digest
from .models import ICP,Evidence,CompanyFit

RUBRIC='deterministic-company-v1'
TRUSTED={'operator_confirmed','provider_observed'}

def qualify(candidate_id,icp,evidence,now):
    icp=ICP.model_validate(icp);evidence=sorted((Evidence.model_validate(e) for e in evidence),key=lambda e:(e.evidence_id,e.revision))
    criteria=[];unknown=False;conflict=False;rejected=False
    for criterion in icp.criteria:
        facts=[e for e in evidence if e.company_candidate_id==candidate_id and e.field==criterion.field and e.provenance in TRUSTED and instant(e.observed_at)<=now<instant(e.expires_at) and e.value is not None]
        values={digest({'value':e.value}):e.value for e in facts}
        if not values:
            state='unknown';reason='missing_or_stale_observed_fact'
            if criterion.required:unknown=True
        elif len(values)>1:
            state='needs_review';reason='conflicting_current_sources';conflict=True
        else:
            value=next(iter(values.values()))
            if criterion.operator=='range':
                valid=type(value) is int
                fits=valid and criterion.minimum<=value<=criterion.maximum
            else:
                valid=type(value) is str
                fits=valid and value.casefold() in {v.casefold() for v in criterion.values}
            state='fit' if fits else 'rejected' if valid else 'unknown';reason='observed_match' if fits else 'observed_mismatch' if valid else 'invalid_fact_type'
            if not valid and criterion.required:unknown=True
            if state=='rejected':rejected=True
        criteria.append({'field':criterion.field,'required':criterion.required,'disposition':state,'reason':reason,'evidence_digests':[digest(e.wire()) for e in facts]})
    # A known negative is sufficient to reject; unknown mandatory facts never
    # become a positive merely because another criterion happened to match.
    disposition='rejected' if rejected else 'needs_review' if conflict else 'unknown' if unknown else 'fit'
    return CompanyFit(artifact_id='qualification:'+candidate_id,revision=1,candidate_id=candidate_id,
      input_digests=[digest(e.wire()) for e in evidence],rubric_revision=RUBRIC,observed_at=stamp(now),
      expires_at=stamp(min([now+timedelta(hours=24)]+[instant(e.expires_at) for e in evidence if instant(e.expires_at)>now])),
      reasons=[c['field']+':'+c['reason'] for c in criteria],disposition=disposition,icp_digest=digest(icp.wire()),criteria=criteria,
      judge_revision=None,prompt_revision=None,judge_state='disabled')

def material_digest(artifact):
    return digest({k:v for k,v in artifact.wire().items() if k not in {'revision','observed_at','expires_at'}})

class QualificationGate:
    def __init__(self,repository,*,judge_enabled=False,judge=None):
        if type(judge_enabled) is not bool:raise ValueError('Explicit judge switch required')
        from .judges import BudgetedFakeJudge
        if judge is not None and type(judge) is not BudgetedFakeJudge:raise PermissionError('Only the bounded fake X-011 judge is enabled before F-016')
        self.repository=repository;self.judge_enabled=judge_enabled;self.judge=judge
    async def evaluate(self,operator,principal,list_id,plan_revision,candidate_id,*,purpose='research'):
        # get() checks current owner/tenant/list/account/source grants and plan
        # authority before evidence is used or exposed to an optional model.
        read=await self.repository.get(principal,{'list_id':list_id,'plan_revision':plan_revision},purpose)
        if candidate_id not in {c['candidate_id'] for c in read['companies']}:raise ValueError('Unknown company candidate')
        icp=ICP.model_validate(read['plan']['icp'])
        evidence=[Evidence.model_validate(e) for e in read['evidence'] if e['company_candidate_id']==candidate_id and set(e['disclosure_fields'])<=set(read['plan']['disclosure_fields'])]
        result=qualify(candidate_id,icp,evidence,self.repository.clock.now())
        company=next(c for c in read['companies'] if c['candidate_id']==candidate_id)
        result=CompanyFit.model_validate({**result.wire(),'input_digests':result.input_digests+[digest(company)]})
        if self.judge_enabled and result.disposition=='fit':
            changes={'judge_revision':getattr(self.judge,'revision','unavailable'),'prompt_revision':getattr(self.judge,'prompt_revision','unavailable')}
            if self.judge is None:changes.update(judge_state='unavailable',disposition='needs_review',reasons=result.reasons+['optional_judge_unavailable'])
            else:
                try:
                    # Never send stale/default/caller-only evidence to the model.
                    selected=[e for e in evidence if e.provenance in TRUSTED and instant(e.observed_at)<=self.repository.clock.now()<instant(e.expires_at)]
                    answer=await self.judge.assess(candidate_id,icp,selected)
                    changes.update(judge_state='completed',disposition=answer.disposition,reasons=result.reasons+answer.reasons)
                except Exception:
                    # X-011 retains unresolved call exposure; same key cannot
                    # launch another adapter invocation or gain a free retry.
                    changes.update(judge_state='unresolved',disposition='needs_review',reasons=result.reasons+['optional_judge_unresolved'])
            result=CompanyFit.model_validate({**result.wire(),**changes})
        old=[a for a in read['company_fit'] if a['candidate_id']==candidate_id]
        if old:
            previous=CompanyFit.model_validate(old[-1])
            if material_digest(previous)==material_digest(result) and instant(previous.expires_at)>self.repository.clock.now():result=previous
            else:result=CompanyFit.model_validate({**result.wire(),'revision':previous.revision+1})
        # Re-check current evidence/criteria before persisting a result after an
        # awaited judge. A changing plan/source is not a completed assessment.
        current=await self.repository.get(principal,{'list_id':list_id,'plan_revision':plan_revision},purpose)
        if current['plan']!=read['plan'] or current['evidence']!=read['evidence'] or current['companies']!=read['companies']:raise ValueError('Qualification context changed')
        await self.repository.put_artifact(operator,list_id,plan_revision,'company_fit',result.wire(),expected_context=read,principal=principal,purpose=purpose)
        return result
    async def enrich(self,operator,principal,list_id,plan_revision,candidate_id,providers,*,purpose='research'):
        # The pipeline exposes downstream ports only behind this gate. Paid
        # execution ports will be supplied by F-016; tests use counting fakes.
        required={'role','email','verifier','news'}
        if set(providers)!=required:raise ValueError('Explicit bounded enrichment ports required')
        assessment=await self.evaluate(operator,principal,list_id,plan_revision,candidate_id,purpose=purpose)
        if assessment.disposition!='fit':return assessment,{}
        outputs={}
        for name in ['role','email','verifier','news']:
            current=await self.repository.get(principal,{'list_id':list_id,'plan_revision':plan_revision},purpose)
            facts=sorted((Evidence.model_validate(e) for e in current['evidence'] if e['company_candidate_id']==candidate_id),key=lambda e:(e.evidence_id,e.revision))
            if digest(current['plan']['icp'])!=assessment.icp_digest or [digest(e.wire()) for e in facts]+[digest(next(c for c in current['companies'] if c['candidate_id']==candidate_id))]!=assessment.input_digests or instant(assessment.expires_at)<=self.repository.clock.now():raise ValueError('Qualification context changed before downstream call')
            outputs[name]=await providers[name](candidate_id,assessment.artifact_id,assessment.revision)
        return assessment,outputs

def labeled_metrics(labeled_results):
    """Fixture diagnostics, never conversion probabilities or contact scores."""
    positives=[result for expected,result in labeled_results if expected=='fit']
    rejected=sum(result.disposition=='rejected' for result in positives)
    return {'labeled_fit':len(positives),'false_rejections':rejected,'false_rejection_fraction':None if not positives else f'{rejected}/{len(positives)}'}
