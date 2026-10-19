"""Fake-only bounded optional opener model. No gateway money is inferred."""
from typing import Annotated
from pydantic import Field
from gortex_gateway.contracts import DTO,Text,digest
from gortex_axi.contracts.extensions import register_domain_schema
from .drafting import grounded_body

SCHEMA='https://schemas.gortex.example/extensions/franco/1.0/research-opener.schema.json'
class Answer(DTO):
    body: Annotated[str,Field(min_length=1,max_length=2000)]

async def run_fake_opener(service,task_id,principal,adapter,person,document,max_rewrites):
    schema=Answer.model_json_schema();schema.update({'$id':SCHEMA,'$schema':'https://json-schema.org/draft/2020-12/schema'});register_domain_schema(SCHEMA,schema)
    expected=grounded_body(person['first_name'],document.claim)
    evidence=[{'evidence_id':document.artifact_id,'source_id':document.source_id,'revision':document.revision,'provenance':document.provenance,'observed_at':document.observed_at,'text':document.claim}]
    fingerprint=digest({'person':person,'document':document.wire()})
    if max_rewrites:
        with service.runtime.transaction() as tx:
            prior=tx.execute('SELECT status FROM axi_model_calls WHERE task_id=? AND call_key=?',(task_id,'opener:'+fingerprint+':0')).fetchone()
            if prior is None or prior[0]!='completed':raise ValueError('An unresolved earlier call cannot authorize a rewrite')
    # One initial call; an explicitly requested rewrite is a new bounded native
    # call, never a retry after an uncertain earlier call.
    return await service.run(task_id,principal,adapter,call_key='opener:'+fingerprint+':'+str(max_rewrites),evidence=evidence,output_schema=SCHEMA,max_input_tokens=6000,max_output_tokens=300,acceptance=lambda v:v['body']==expected)
