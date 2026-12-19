"""Optional scoped operations projection; no private graph/message payloads."""
import json
from copy import deepcopy
from typing import Annotated,Literal
from pydantic import Field
from gortex_axi.auth import Scope
from gortex_axi.connectors.models import DTO
from gortex_axi.contracts import result_model
from gortex_axi.contracts.extensions import register_domain_contract
from gortex_axi.discovery import Registration
from gortex_axi.tasks.runtime import TaskError,stamp
from franco.coordination.repository import rows,one

INSPECT='franco.inspect_operations.v1'
RECONCILE='franco.reconcile_dispatch.v1'
class Wire(DTO):
 def wire(self):return self.model_dump(mode='json')
class Selection(Wire):
 company_id:Annotated[str,Field(min_length=1,max_length=256)]
class Action(Wire):
 action_id:str
 attempt_id:str
 proposal_id:str
 proposal_revision:int
 state:str
 acceptance_level:str
 evidence_refs:list[str]
 observed_at:str|None
 next_action:str
class Workflow(Wire):
 workflow_id:str
 phase:str
 waiting_reason:str|None
 business_status:str
 proposal_revision:int|None
class View(Wire):
 status:Literal['retrieved']
 observed_at:str
 company_id:str
 context:result_model('franco.account_context.v2')
 hold_owner:str|None
 actions:list[Action]
 workflows:list[Workflow]
 pending_decision:str|None
 next_action:str
class Reconcile(Wire):
 action_id:Annotated[str,Field(min_length=1,max_length=256)]
class Reconciled(Wire):
 status:Literal['observed']
 action_id:str
 state:str
 next_action:str

class Operations:
 def __init__(self,service,*,reconciler=None):
  self.service,self.state,self.policy,self.clock=service,service.state,service.policy,service.clock
  self.reconciler=reconciler
  self.register(INSPECT,Selection,View,'read',['peer','owner','executor'])
  if reconciler is not None:self.register(RECONCILE,Reconcile,Reconciled,'local_write',['owner','executor'])
 def company(self,action_id):
  with self.service.runtime.transaction() as db:
   row=db.execute("SELECT payload FROM axi_records WHERE namespace='franco.account_permits' AND record_id=?",(action_id,)).fetchone()
   if row:return json.loads(row[0])['permit']['company_id']
   row=db.execute('SELECT p.payload FROM axi_actions a JOIN axi_proposals p ON p.proposal_id=a.proposal_id AND p.revision=a.proposal_revision WHERE a.action_id=?',(action_id,)).fetchone()
   if row:return json.loads(row[0])['company_id']
  raise TaskError('inaccessible_object',status=404)
 def scope(self,value):return Scope(accounts={value['company_id'] if 'company_id' in value else self.company(value['action_id'])})
 def register(self,name,input_type,output_type,effect,callers):
  register_domain_contract(name,input_type,output_type)
  cap=dict(name=name,summary='Inspect account holds, durable attempts, submission evidence and next recovery action.' if name==INSPECT else 'Read provider evidence for the existing action; never resubmit it.',when_to_use='Explain blocked selected-account work or reconcile a retained uncertain action.',effect=effect,allowed_caller_classes=callers,implementation_status='implemented',availability='authorized',input_schema=name+'.input.schema.json',result_schema=name+'.result.schema.json',preconditions=['Current configured owner/account grant.','Reconciliation uses the configured executor and retained attempt only.'],errors=['scope_denied','inaccessible_object','dependency_unavailable'],completion_means='Current projection or evidence observation; acceptance is submission only.',does_not_imply=['Delivery, meeting, new action authority or suppression removal.'],implementation_tasks=['F-013'],examples={'request':'local','result':'local'})
  request=dict(version='axi.task.v1',request_id='inspect',idempotency_key='inspect',capability=name,purpose='gtm.warm_path',input={'company_id':'account'} if name==INSPECT else {'action_id':'action'},deadline_at='2027-01-01T00:00:00Z',budget=dict(max_child_calls=0,max_depth=0,max_external_actions=0,max_model_calls=0,max_input_tokens=0,max_output_tokens=0))
  example=dict(status='retrieved',observed_at='2026-10-18T12:00:00Z',company_id='account',context=deepcopy(self.service.registry._entries['franco.account_context.v2'].result_example),hold_owner=None,actions=[],workflows=[],pending_decision=None,next_action='refresh_context') if name==INSPECT else dict(status='observed',action_id='action',state='delivery_unknown',next_action='reconcile_existing_attempt')
  async def handler(v,p):return await (self.inspect(p,v.company_id) if name==INSPECT else self.reconcile(p,v.action_id))
  self.service.registry.register(Registration(cap,handler,request,example,scope_resolver=self.scope))
 async def inspect(self,p,company):
  if self.service.rollout:await self.service.rollout.before(p,INSPECT,{'company_id':company})
  self.policy.authorize(p,INSPECT,'gtm.warm_path',scope=Scope(accounts={company}),effect='read')
  context=await self.service.context.inspect(p,company)
  actions=[];workflows=[];hold_owner=None
  async with self.state.read_snapshot() as db:
   if context.get('reservation'):
    holder=await one(db,'SELECT holder FROM account_reservations WHERE reservation_id=? AND company_id=?',(context['reservation']['reservation_id'],company))
    hold_owner=holder[0] if holder else None
   own=await rows(db,'SELECT a.*,t.attempt_id,t.state,t.receipt FROM axi_actions a JOIN axi_attempts t USING(action_id) JOIN axi_proposals p ON p.proposal_id=a.proposal_id AND p.revision=a.proposal_revision WHERE json_extract(p.payload,\'$.company_id\')=?',(company,))
   for row in own:actions.append(self.action(row,json.loads(row['receipt']) if row['receipt'] else None))
   permits=await rows(db,"SELECT record_id,payload FROM axi_records WHERE namespace='franco.account_permits' AND json_extract(payload,'$.permit.company_id')=?",(company,))
   for record in permits:
    permit=json.loads(record['payload'])['permit'];obs=await one(db,"SELECT payload FROM axi_records WHERE namespace='franco.action_observations' AND record_id=?",(record['record_id'],))
    observation=json.loads(obs[0]) if obs else {};actions.append(self.action(dict(permit,attempt_id=json.loads(record['payload'])['binding']['attempt_id'],state=observation.get('state','unobserved')),observation))
   for row in await rows(db,"SELECT payload FROM axi_records WHERE namespace='franco.warm_workflows' AND json_extract(payload,'$.selection.company_id')=?",(company,)):
    w=json.loads(row[0]);workflows.append(Workflow(workflow_id=w['workflow_id'],phase=w['phase'],waiting_reason=w['waiting_reason'],business_status=w['business_status'],proposal_revision=w['proposal']['revision'] if w.get('proposal') else None).wire())
  pending='exact_owner_review' if any(w['phase']=='owner_review' for w in workflows) else None
  next_action='reconcile_existing_attempt' if any(a['state'] in {'dispatching','delivery_unknown','recovery_required','prepared','unobserved'} for a in actions) else 'review_exact_proposal' if pending else 'observe_reply_or_owner_release' if context['reservation'] else 'refresh_context'
  return View(status='retrieved',observed_at=stamp(self.clock.now()),company_id=company,context=context,hold_owner=hold_owner,actions=actions,workflows=workflows,pending_decision=pending,next_action=next_action).wire()
 def action(self,row,receipt):
  r=receipt or {};state=r.get('state',row['state']);evidence=r.get('provider_evidence_ref') or r.get('provider_evidence') or r.get('evidence_ref')
  return Action(action_id=row['action_id'],attempt_id=row['attempt_id'],proposal_id=row['proposal_id'],proposal_revision=row['proposal_revision'],state=state,acceptance_level=r.get('acceptance_level','submission_accepted' if state=='accepted' else 'unknown'),evidence_refs=[evidence] if isinstance(evidence,str) else [],observed_at=r.get('observed_at'),next_action='reconcile_existing_attempt' if state in {'dispatching','delivery_unknown','prepared','unobserved'} else 'observe_reply_or_owner_release' if state=='accepted' else 'replan_after_no_effect').wire()
 async def reconcile(self,p,action):
  self.policy.authorize(p,RECONCILE,'gtm.warm_path',scope=self.scope({'action_id':action}),effect='local_write',allowed_caller_classes={'owner','executor'})
  if p.caller_class=='owner':self.policy.authorize_control(p)
  if self.reconciler is None:raise TaskError('dependency_unavailable')
  value=await self.reconciler(action)
  return Reconciled(status='observed',action_id=action,state=value['state'],next_action='reconcile_existing_attempt' if value['state'] in {'dispatching','delivery_unknown'} else 'inspect_account_waiting_policy').wire()

def routes(app,operations,auth):
 from fastapi import Request
 from gortex_axi.http.app import principal
 @app.get('/domain/v1/operations/accounts/{company_id}')
 async def account(company_id:str,request:Request):return await operations.inspect(principal(request,auth),company_id)
 return app
