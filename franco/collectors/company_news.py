"""Resolve retained article evidence; a SERP snippet alone is never an event."""
from datetime import timedelta
from typing import Annotated,Literal
from urllib.parse import urlsplit
from pydantic import Field
from gortex_gateway.contracts import DTO,Id,Text,Digest,digest
from gortex_axi.tasks.runtime import instant,stamp

class NewsDocument(DTO):
    artifact_id: Id
    revision: Annotated[int,Field(ge=1,le=2**53-1)]
    company_candidate_id: Id
    company_domain: Id
    company_name: Id
    url: Text
    published_at: Id | None
    observed_at: Id
    expires_at: Id
    source_id: Id
    provenance: Literal['operator_confirmed','provider_observed','search_snippet']
    identity_evidence_digest: Digest | None
    content: Annotated[str,Field(max_length=4000)]
    claim: Text
    content_hash: Digest

def assess_news(document,*,company_domain,company_name,now,allowed_sources):
    d=NewsDocument.model_validate(document)
    if d.source_id not in allowed_sources:raise PermissionError('Current news source grant required')
    if digest({'content':d.content})!=d.content_hash:return 'conflicting_content'
    if d.company_domain.casefold()!=company_domain.casefold():return 'namesake_or_wrong_domain'
    if d.company_name.casefold()!=company_name.casefold():return 'ambiguous_company_name'
    if urlsplit(d.url).scheme!='https' or not urlsplit(d.url).hostname:return 'unavailable_source'
    if d.provenance=='search_snippet' or d.identity_evidence_digest is None:return 'unconfirmed_identity_or_snippet'
    if d.published_at is None:return 'missing_publication_date'
    published=instant(d.published_at)
    if published>now:return 'future_publication'
    if published<now-timedelta(days=90):return 'stale_publication'
    if instant(d.observed_at)>now or instant(d.expires_at)<=now:return 'stale_observation'
    if not d.claim or d.claim not in d.content:return 'unsupported_claim'
    if any(word in d.claim.casefold() for word in ['tracking pixel','ad spend','advertising spend']):return 'unsupported_ad_spend_inference'
    return 'relevant'

async def collect_news(providers,step,query):
    # Caller cannot supply URLs, headers, credentials or an article-fetch fallback.
    return await providers.acquire(step,'serper.company_news',{'query':query})
