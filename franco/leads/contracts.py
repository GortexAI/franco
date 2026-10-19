"""Explicit additive contracts; no mutation of native AXI 1.0 schema bytes."""
from typing import Annotated,Literal
from pydantic import Field
from gortex_gateway.contracts import DTO,Id,Positive,Count,Text,ConnectionRef
from gortex_axi.contracts.extensions import register_domain_contract
from .models import ICP,LeadPlan,PersonCandidate,CompanyCandidate,Promotion,StageResult,Ids,Evidence,CompanyFit,RoleFit,Verification,NewsRelevance,OpenerQuality,OpenerDraft,GatewayCostProjection

class PlanInput(DTO):
    list_id: Id
    expected_revision: Count
    authorization_id: Id
    icp: ICP
    inputs: Annotated[dict[Id,Text],Field(max_length=20)]
    disclosure_fields: Ids
    operations: Ids
    connections: Annotated[list[ConnectionRef],Field(max_length=20)]
    max_calls: Count

class PlanResult(DTO):
    status: Literal['planned']
    plan: LeadPlan
    execution_available: bool = False

class BuildInput(DTO):
    list_id: Id
    plan_revision: Positive

class BuildResult(DTO):
    status: Literal['reviewable','partial','needs_review']
    list_id: Id
    plan_revision: Positive
    stages: Annotated[list[StageResult],Field(max_length=100)]
    admission: Literal['research_only'] = 'research_only'

class GetInput(DTO):
    list_id: Id
    plan_revision: Positive
    offset: Annotated[int,Field(ge=0,le=100)] = 0
    limit: Annotated[int,Field(ge=1,le=100)] = 100

from franco.collectors.company_news import NewsDocument

class GetResult(DTO):
    gateway_cost_projections: Annotated[list[GatewayCostProjection],Field(max_length=100)] = []
    next_offset: Count | None = None
    news_document: Annotated[list[NewsDocument],Field(max_length=100)] = []
    status: Literal['retrieved']
    plan: LeadPlan
    companies: Annotated[list[CompanyCandidate],Field(max_length=100)]
    people: Annotated[list[PersonCandidate],Field(max_length=100)]
    stages: Annotated[list[StageResult],Field(max_length=100)]
    promotions: Annotated[list[Promotion],Field(max_length=100)]
    evidence: Annotated[list[Evidence],Field(max_length=100)] = []
    company_fit: Annotated[list[CompanyFit],Field(max_length=100)] = []
    role_fit: Annotated[list[RoleFit],Field(max_length=100)] = []
    verification: Annotated[list[Verification],Field(max_length=100)] = []
    news_relevance: Annotated[list[NewsRelevance],Field(max_length=100)] = []
    opener_quality: Annotated[list[OpenerQuality],Field(max_length=100)] = []
    opener: Annotated[list[OpenerDraft],Field(max_length=100)] = []
    coverage: Literal['unknown','partial','complete']

class Selection(DTO):
    candidate_id: Id
    revision: Positive

class PromoteInput(DTO):
    list_id: Id
    plan_revision: Positive
    selected: Annotated[list[Selection],Field(min_length=1,max_length=100)]

class PromoteResult(DTO):
    status: Literal['promoted','reviewed']
    list_id: Id
    plan_revision: Positive
    promotions: Annotated[list[Promotion],Field(min_length=1,max_length=100)]
    campaign_enrolled: Literal[False] = False

CONTRACTS={
 'franco.plan_lead_list.v1':(PlanInput,PlanResult,'local_write','A saved immutable research plan; no provider or model request.'),
 'franco.build_lead_list.v1':(BuildInput,BuildResult,'external_action','A reviewable partial or complete research list; no campaign enrollment.'),
 'franco.get_lead_list.v1':(GetInput,GetResult,'read','Stored scoped research artifacts and explicit coverage.'),
 'franco.promote_leads.v1':(PromoteInput,PromoteResult,'local_write','Selected identities linked to non-executable sales records; no campaign enrollment.'),
}

def install_contracts():
    for name,(request,result,_,_) in CONTRACTS.items():register_domain_contract(name,request,result)

def descriptors(execution_available=False):
    return [{'name':name,'summary':completion,'when_to_use':completion,'effect':effect,
      'allowed_caller_classes':['owner','peer'],'implementation_status':'planned' if effect=='external_action' and not execution_available else 'implemented',
      'availability':'unavailable' if effect=='external_action' and not execution_available else 'authorized',
      'input_schema':name+'.input.schema.json',
      'result_schema':name+'.result.schema.json',
      'preconditions':['Current native capability and list resource grant.','Current server-owned research authorization binding owner, tenant, caller and exact plan revision.'],
      'errors':['scope_denied','invalid_request','stale_plan','context_changed','dependency_unavailable','idempotency_conflict'],
      'completion_means':completion,'does_not_imply':['Send authority, enrollment, consent, warm relationships or a spendable balance.'],
      'implementation_tasks':['F-015','F-016','F-019'],'examples':{'request':'examples/'+name+'.request.json','result':'examples/'+name+'.result.json'}} for name,(_,_,effect,completion) in CONTRACTS.items()]
