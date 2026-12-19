"""Explicit staged admission and nonmonetary cutover evidence.

This is server configuration, never an operation peers can change. Real process
shutdown/credential revocation are operator obligations; synthetic evidence alone
cannot certify a production account. The external dispatch fence is not a DB.
"""
from dataclasses import dataclass,replace,asdict
from gortex_axi.tasks.runtime import TaskError,stamp
from .repository import CoordinationRepository
from typing import Literal
from gortex_axi.connectors.models import DTO

class ShadowInput(DTO):
 company_id:str
 def wire(self):return self.model_dump(mode='json')
class ShadowOutput(DTO):
 status:Literal['observed']
 predicted_admission:bool
 actual_activity:str
 context_version:str
 def wire(self):return self.model_dump(mode='json')

SHADOW='franco.shadow_account_decision.v1'
STAGES=('off','context','shadow','arbitration','reviewed','selected_execution')
READS={'franco.list_targets.v1','franco.account_context.v2','franco.get_reservation.v1','franco.list_events.v1','franco.inspect_operations.v1'}
MAINTENANCE={'franco.record_action_receipt.v1','franco.release_reservation.v1','franco.reconcile_dispatch.v1'}
@dataclass(frozen=True)
class CutoverEvidence:
 sender_account_id:str
 executor_id:str
 stopped_instances:tuple[str,...]
 retired_credential_refs:tuple[str,...]
 evidence_refs:tuple[str,...]
 validation_level:str='operator_attested'
 def validate(self):
  if not all([self.sender_account_id,self.executor_id,self.stopped_instances,self.retired_credential_refs,self.evidence_refs]) or self.validation_level not in {'synthetic_verified','operator_attested'}:raise ValueError('Complete cutover inventory/evidence required')

class Rollout:
 def __init__(self,service,stage='context',*,cutover=None,sender_aliases=()):
  if stage not in STAGES:raise ValueError('Unknown rollout stage')
  self.service=service;self.stage=stage;self.cutover=cutover;self.aliases=frozenset(sender_aliases)
  self._validate();service.rollout=self;service.state.coordination_rollout=self
  self.register_shadow()
  for name,entry in list(service.registry._entries.items()):
   service.registry._entries[name]=replace(entry,availability=lambda p,n=name:self.availability(n))
 def _validate(self):
  if self.stage=='selected_execution':
   if not isinstance(self.cutover,CutoverEvidence):raise ValueError('Selected execution needs cutover evidence')
   self.cutover.validate()
 def configure(self,operator,stage,*,cutover=None):
  self.service.policy.authorize_control(operator)
  if stage not in STAGES:raise ValueError('Unknown rollout stage')
  old=self.stage,self.cutover;self.stage=stage;self.cutover=cutover or self.cutover
  try:self._validate()
  except Exception:self.stage,self.cutover=old;raise
 def availability(self,name):
  if name==SHADOW:return 'authorized' if self.stage=='shadow' else 'configured'
  if name in MAINTENANCE:return 'authorized'
  if name in READS:return 'authorized' if self.stage!='off' else 'configured'
  if name=='franco.start_warm_intro.v1':return 'authorized' if STAGES.index(self.stage)>=STAGES.index('reviewed') else 'configured'
  if name=='franco.authorize_action.v1':return 'authorized' if self.stage=='selected_execution' else 'configured'
  return 'authorized' if STAGES.index(self.stage)>=STAGES.index('arbitration') else 'configured'
 async def before(self,principal,name,value):
  if name in MAINTENANCE or self.availability(name)=='authorized':return
  raise TaskError('admission_closed',recovery='request_review')
 def register_shadow(self):
  from typing import Literal
  from gortex_axi.connectors.models import DTO
  from gortex_axi.contracts.extensions import register_domain_contract
  from gortex_axi.contracts.schema import CAPABILITIES
  from gortex_axi.discovery import Registration
  from gortex_axi.auth import Scope
  from copy import deepcopy
  register_domain_contract(SHADOW,ShadowInput,ShadowOutput)
  cap=deepcopy(CAPABILITIES['franco.account_context.v2']);cap.update(name=SHADOW,summary='Record a shadow admission prediction without acquiring a reservation or sending.',effect='local_write',implementation_status='implemented',availability='authorized',input_schema=SHADOW+'.input.schema.json',result_schema=SHADOW+'.result.schema.json',implementation_tasks=['F-014'],preconditions=['Explicit shadow stage and current selected-account grant.'],completion_means='A shadow prediction and observed activity were recorded; no reservation or external action.',does_not_imply=['Account ownership, proposal approval, sending, delivery or a business outcome.'],examples={'request':SHADOW+'.request.json','result':SHADOW+'.result.json'})
  request=dict(version='axi.task.v1',request_id='shadow',idempotency_key='shadow',capability=SHADOW,purpose='gtm.warm_path',input={'company_id':'account'},deadline_at='2027-01-01T00:00:00Z',budget=dict(max_child_calls=0,max_depth=0,max_external_actions=0,max_model_calls=0,max_input_tokens=0,max_output_tokens=0))
  async def handler(v,p):
   if self.stage!='shadow':raise TaskError('admission_closed')
   self.service.policy.authorize(p,SHADOW,'gtm.warm_path',scope=Scope(accounts={v.company_id}),effect='local_write')
   snapshot=await self.service.context.inspect(p,v.company_id)
   value=dict(status='observed',predicted_admission=snapshot['context_status']=='clear' and snapshot['reservation'] is None,actual_activity=snapshot['context_status'],context_version=snapshot['context_version'])
   from uuid import uuid4
   async with self.service.state.transaction() as db:await CoordinationRepository(db,self.service.state.owner_id).put('franco.shadow_decisions','shadow_'+uuid4().hex,dict(value,company_id=v.company_id,observed_at=stamp(self.service.clock.now())))
   return value
  self.service.registry.register(Registration(cap,handler,request,dict(status='observed',predicted_admission=False,actual_activity='unknown',context_version='context'),scope_resolver=lambda v:Scope(accounts={v['company_id']})))
 def guard_send(self,account,executor,*,coordinated=True):
  if not coordinated and self.stage!='selected_execution':return
  if self.stage!='selected_execution' or self.cutover is None:raise TaskError('admission_closed',recovery='request_review')
  if account not in {self.cutover.sender_account_id}|self.aliases or executor!=self.cutover.executor_id:raise PermissionError('Retired sender/executor path')
