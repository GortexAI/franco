"""Optional fake-only company judge through the bounded shared X-011 runner.

The live branch needs F-016's authoritative model budget integration. A data
budget reference or an ordinary Franco Brain is never enough to enable it.
"""
import json
from typing import Literal,Annotated
from pydantic import Field
from gortex_axi.models import FakeModel
from gortex_axi.contracts.extensions import register_domain_schema
from gortex_gateway.contracts import DTO,Id,Text,digest

JUDGE_SCHEMA='https://schemas.gortex.example/extensions/franco/1.0/company-judge.schema.json'
class JudgeResult(DTO):
    candidate_id: Id
    evidence_digest: Annotated[str,Field(pattern=r'^sha256:[a-f0-9]{64}$')]
    disposition: Literal['fit','needs_review']
    reasons: Annotated[list[Text],Field(max_length=10)]

def install_judge_schema():
    schema=JudgeResult.model_json_schema();schema.update({'$id':JUDGE_SCHEMA,'$schema':'https://json-schema.org/draft/2020-12/schema'})
    register_domain_schema(JUDGE_SCHEMA,schema)

class BudgetedFakeJudge:
    revision='fake-company-judge-v1'
    prompt_revision='company-criteria-v1'
    def __init__(self,model_service,task_id,principal,adapter,*,max_input_tokens=6000,max_output_tokens=300):
        if type(adapter) is not FakeModel:raise PermissionError('Live qualification judge requires F-016; fake adapter only')
        if any(type(n) is not int or n<1 for n in (max_input_tokens,max_output_tokens)):raise ValueError('Positive native model bounds required')
        self.service=model_service;self.task_id=task_id;self.principal=principal;self.adapter=adapter
        self.max_input_tokens=max_input_tokens;self.max_output_tokens=max_output_tokens
        install_judge_schema()
    async def assess(self,candidate_id,icp,evidence):
        fingerprint=digest({'candidate_id':candidate_id,'icp':icp.wire(),'evidence':[e.wire() for e in evidence]})
        # Only evidence passed through the gate's source/disclosure filter enters
        # context. Task IDs and intent/purpose come from the authenticated runtime.
        packet=[{'evidence_id':e.evidence_id,'source_id':e.source_id,'revision':e.revision,'provenance':e.provenance,'observed_at':e.observed_at,
          'text':json.dumps({'candidate_id':candidate_id,'icp':icp.wire(),'field':e.field,'value':e.value,'evidence_digest':fingerprint},sort_keys=True)} for e in evidence]
        output=await self.service.run(self.task_id,self.principal,self.adapter,call_key='company-judge:'+fingerprint,evidence=packet,
          output_schema=JUDGE_SCHEMA,max_input_tokens=self.max_input_tokens,max_output_tokens=self.max_output_tokens,
          acceptance=lambda value:value['candidate_id']==candidate_id and value['evidence_digest']==fingerprint)
        return JudgeResult.model_validate(output)
