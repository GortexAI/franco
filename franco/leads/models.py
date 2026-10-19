"""Research domain 1.0: evidence and assessments never confer send authority."""
from typing import Annotated, Literal
from pydantic import Field, model_validator
from gortex_gateway.contracts import DTO, Id, Text, Positive, Count, Digest, ConnectionRef,FinancialPosition,Quantity,Price
from gortex_axi.contracts import validate

Ids = Annotated[list[Id], Field(max_length=100)]
Digests = Annotated[list[Digest], Field(max_length=100)]

class Timed(DTO):
    @model_validator(mode='after')
    def timestamps(self):
        for key in ('observed_at','expires_at'):
            value=getattr(self,key,None)
            if value is not None:validate('common.schema.json#/$defs/timestamp',value)
        return self

class Criterion(DTO):
    field: Literal['industry','employee_count','country']
    required: bool
    operator: Literal['one_of','range']
    values: Annotated[list[Id],Field(max_length=30)]
    minimum: Count | None
    maximum: Count | None
    @model_validator(mode='after')
    def consistent(self):
        if self.field=='employee_count':
            if self.operator!='range' or self.values or self.minimum is None or self.maximum is None or self.minimum>self.maximum:raise ValueError('Employee range required')
        elif self.operator!='one_of' or not self.values or self.minimum is not None or self.maximum is not None:raise ValueError('Categorical values required')
        return self

class ICP(DTO):
    icp_id: Id
    revision: Positive
    criteria: Annotated[list[Criterion],Field(min_length=1,max_length=20)]
    @model_validator(mode='after')
    def unique(self):
        if len({c.field for c in self.criteria})!=len(self.criteria):raise ValueError('One criterion per fact')
        return self

class ResearchAuthorization(Timed):
    authorization_id: Id
    revision: Positive
    owner_id: Id
    tenant_id: Id
    caller_id: Id
    grant_id: Id
    grant_revision: Positive
    purpose: Id
    list_ids: Ids
    allowed_input_fields: Ids
    disclosure_fields: Ids
    operations: Ids
    connections: Annotated[list[ConnectionRef],Field(max_length=20)]
    max_calls: Count
    gateway_budget_plan_ref: Id
    gateway_authorization_ref: Id
    expires_at: Id
    revoked: bool = False

class LeadPlan(Timed):
    list_id: Id
    revision: Positive
    owner_id: Id
    tenant_id: Id
    caller_id: Id
    purpose: Id
    authorization_id: Id
    authorization_revision: Positive
    authorization_digest: Digest
    icp: ICP
    inputs: Annotated[dict[Id,Text],Field(max_length=20)]
    disclosure_fields: Ids
    operations: Ids
    connections: Annotated[list[ConnectionRef],Field(max_length=20)]
    max_calls: Count
    gateway_budget_plan_ref: Id
    gateway_authorization_ref: Id
    expires_at: Id
    operation_digests: Annotated[dict[Id,Digest],Field(max_length=20)]
    admission: Literal['research_only'] = 'research_only'
    coverage: Literal['unknown'] = 'unknown'
    model_execution: Literal['unavailable'] = 'unavailable'

class Evidence(Timed):
    evidence_id: Id
    revision: Positive
    company_candidate_id: Id
    field: Literal['industry','employee_count','country','identity','news']
    value: Id | Count | None
    source_id: Id
    provenance: Literal['provider_observed','operator_confirmed','caller_reported','search_default','config_default']
    observed_at: Id
    expires_at: Id
    disclosure_fields: Ids

class Assessment(Timed):
    artifact_id: Id
    revision: Positive
    candidate_id: Id
    input_digests: Digests
    rubric_revision: Id
    observed_at: Id
    expires_at: Id
    reasons: Annotated[list[Text],Field(max_length=30)]

class CriterionAssessment(DTO):
    field: Literal['industry','employee_count','country']
    required: bool
    disposition: Literal['fit','rejected','unknown','needs_review']
    reason: Literal['missing_or_stale_observed_fact','conflicting_current_sources','observed_match','observed_mismatch','invalid_fact_type']
    evidence_digests: Digests

class CompanyFit(Assessment):
    kind: Literal['company_fit'] = 'company_fit'
    disposition: Literal['fit','rejected','unknown','needs_review']
    icp_digest: Digest
    criteria: Annotated[list[CriterionAssessment],Field(max_length=20)]
    judge_revision: Id | None
    schema_revision: Literal['franco.qualification.v1'] = 'franco.qualification.v1'
    prompt_revision: Id | None
    judge_state: Literal['disabled','unavailable','completed','unresolved']

class RoleFit(Assessment):
    kind: Literal['role_fit'] = 'role_fit'
    disposition: Literal['fit','rejected','unknown','needs_review']

class Verification(Assessment):
    kind: Literal['verification'] = 'verification'
    disposition: Literal['verified','risky','invalid','unknown']

class NewsRelevance(Assessment):
    kind: Literal['news_relevance'] = 'news_relevance'
    disposition: Literal['relevant','irrelevant','unknown']

class OpenerQuality(Assessment):
    kind: Literal['opener_quality'] = 'opener_quality'
    disposition: Literal['grounded','unsupported','unknown','needs_review']

class OpenerDraft(Timed):
    artifact_id: Id
    revision: Positive
    candidate_id: Id
    body: Annotated[str,Field(max_length=4000)]
    evidence_digests: Digests
    prompt_revision: Id
    observed_at: Id
    expires_at: Id
    admission: Literal['research_only'] = 'research_only'

class CompanyCandidate(DTO):
    candidate_id: Id
    revision: Positive
    company_id: Id
    evidence_ids: Ids
    admission: Literal['research_only'] = 'research_only'

class PersonCandidate(Timed):
    candidate_id: Id
    revision: Positive
    company_candidate_id: Id
    company_id: Id
    first_name: Id
    last_name: Id
    title: Id
    email: Annotated[str,Field(min_length=3,max_length=254)]
    evidence_digests: Digests
    company_context_digest: Digest | None = None
    observed_at: Id
    expires_at: Id
    admission: Literal['research_only'] = 'research_only'

class GatewayReference(DTO):
    action_id: Id
    plan_ref: Id
    attempt_ref: Id | None
    receipt_ref: Id | None
    certainty: Literal['unknown','no_effect','accepted','settled']
    cost_projection: Literal['unknown','pending','settled']

class GatewayCostProjection(DTO):
    action_id: Id | None
    attempt_id: Id | None
    operation: Id
    financial: FinancialPosition | None
    quantity: Quantity | None
    price: Price | None
    source: Literal['gateway_receipt_projection'] = 'gateway_receipt_projection'
    safe_next_action: Text

class StageResult(DTO):
    stage_id: Id
    revision: Positive
    stage: Literal['company_search','qualification','role','email','verification','news','opener']
    state: Literal['pending','completed','unavailable','needs_review']
    artifact_ids: Ids
    gateway_actions: Annotated[list[GatewayReference],Field(max_length=100)]
    reasons: Annotated[list[Text],Field(max_length=30)]

class Promotion(DTO):
    candidate_id: Id
    candidate_revision: Positive
    prospect_id: Id | None
    disposition: Literal['promoted','already_present','blocked','needs_review'] = 'promoted'
    reasons: Annotated[list[Text],Field(max_length=10)] = []
    admission: Literal['research_only'] = 'research_only'
