"""Pure Writer prompt/response helpers and isolated research draft generation."""
def personal_email_instructions(facts):
    return f'''

Write ONE cold email (the very first touch) to this specific person.

FACTS — everything you know about them. Every claim about the prospect in
your email must come from these facts. If a fact isn't listed here, you
don't know it — do not invent funding rounds, mutual contacts, metrics,
or anything else:
{chr(10).join(facts)}

Requirements:
- Under 75 words. One specific observation from the FACTS above, one
  question. No pitch, no product name.
- Write the actual text (no merge variables — you know their name/company).
- Subject: lowercase, 2-5 words.
- Follow every STRICT EMAIL RULE above.

Return ONLY JSON: {{"subject": "...", "body": "..."}}'''

def parse_personal_email(result):
    if not isinstance(result,dict):return None
    subject=str(result.get('subject') or '').strip();body=str(result.get('body') or '').strip()
    return {'subject':subject[:120],'body':body[:2000]} if subject and body else None

def grounded_body(first_name,claim):
    return f'Hi {first_name}, {claim} How does this affect your team?'

async def research_opener(repository,principal,list_id,revision,person,news_documents,*,task_id=None,model_service=None,adapter=None,max_rewrites=0):
    """No state writes or orchestration; optional fake work uses durable X-011.

    Live metered model budgets remain unavailable. No Brain/subprocess adapter
    can be passed into this research-only seam.
    """
    from gortex_gateway.contracts import digest
    from gortex_axi.tasks.runtime import instant,stamp
    from franco.collectors.company_news import assess_news,NewsDocument
    from franco.leads.models import OpenerDraft,OpenerQuality
    from gortex_axi.models import FakeModel
    if type(max_rewrites) is not int or not 0<=max_rewrites<=1:raise ValueError('At most one explicitly budgeted rewrite')
    if adapter is not None and type(adapter) is not FakeModel:raise PermissionError('Only bounded fake model execution is enabled')
    read=await repository.get(principal,{'list_id':list_id,'plan_revision':revision},'research')
    grant=repository.policy.active_grant(principal)
    if person['candidate_id'] not in {p['candidate_id'] for p in read['people']}:raise PermissionError('Selected person unavailable')
    if person!=next(p for p in read['people'] if p['candidate_id']==person['candidate_id']):raise PermissionError('Selected person revision changed')
    if instant(person['observed_at'])>repository.clock.now() or instant(person['expires_at'])<=repository.clock.now():raise PermissionError('Selected identity stale')
    retained={digest(n) for n in read.get('news_document',[])}
    company=next((c for c in read['companies'] if c['candidate_id']==person['company_candidate_id']),None)
    if company is None:raise PermissionError('Company unavailable')
    account=await repository.state.get_company(company['company_id'])
    valid=[]
    identity_evidence={digest(e) for e in read['evidence'] if e['company_candidate_id']==person['company_candidate_id'] and e['field']=='identity' and e['provenance'] in {'operator_confirmed','provider_observed'} and instant(e['observed_at'])<=repository.clock.now()<instant(e['expires_at'])}
    for document in news_documents:
        if digest(document) not in retained:continue
        if document['identity_evidence_digest'] not in identity_evidence:continue
        if assess_news(document,company_domain=account.domain,company_name=account.name,now=repository.clock.now(),allowed_sources=grant.scope.sources)=='relevant':valid.append(NewsDocument.model_validate(document))
    valid=list({d.content_hash:d for d in valid}.values())
    if not valid:return {'draft':None,'quality':None,'reason':'No current identity-bound supported company event','model_status':'not_called'}
    by_url={}
    for document in valid:
        by_url.setdefault(document.url,set()).add(document.content_hash)
    if any(len(hashes)>1 for hashes in by_url.values()):return {'draft':None,'quality':None,'reason':'Conflicting retained article content','model_status':'not_called'}
    selected=valid[0];body=grounded_body(person['first_name'],selected.claim);ref=digest(selected.wire())
    if len(body.split())>=75:return {'draft':None,'quality':None,'reason':'Supported observation exceeds the bounded first-touch length','model_status':'not_called'}
    model_status='not_called'
    if adapter is not None:
        if model_service is None or task_id is None:raise ValueError('Native task/model runner required')
        from .opener_model import run_fake_opener
        try:
            answer=await run_fake_opener(model_service,task_id,principal,adapter,person,selected,max_rewrites)
            body=answer['body'];model_status='completed_fake'
        except Exception:return {'draft':None,'quality':None,'reason':'Native model allowance exhausted or output unresolved/unsupported','model_status':'unresolved_fake'}
    current=await repository.get(principal,{'list_id':list_id,'plan_revision':revision},'research')
    if current!=read:raise ValueError('Research facts changed during drafting')
    now=stamp(repository.clock.now());expires=min(person['expires_at'],selected.expires_at)
    draft=OpenerDraft(artifact_id='opener:'+person['candidate_id'],revision=1,candidate_id=person['candidate_id'],body=body,evidence_digests=[ref],prompt_revision='grounded-first-touch1',observed_at=now,expires_at=expires)
    quality=OpenerQuality(artifact_id='opener-quality:'+person['candidate_id'],revision=1,candidate_id=person['candidate_id'],input_digests=[ref,digest(draft.wire())],rubric_revision='claim-grounding1',observed_at=now,expires_at=expires,reasons=['Every factual claim is an exact supported current source span','Role relevance and company fit remain separate assessments'],disposition='grounded')
    return {'draft':draft.wire(),'quality':quality.wire(),'reason':None,'model_status':model_status}
