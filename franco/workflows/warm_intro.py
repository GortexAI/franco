"""Durable phases/child references over AXI records; no second task framework."""
import asyncio,json
from dataclasses import asdict
from datetime import timedelta
from typing import Annotated,Literal
from uuid import uuid4
from urllib.parse import quote
import httpx
from pydantic import Field
from gortex_axi.auth import Principal,Scope,Delegator
from gortex_axi.auth.delegation import Dependency
from gortex_axi.connectors.models import DTO,Id
from gortex_axi.contracts import input_model,result_model
from gortex_axi.contracts.extensions import register_domain_contract
from gortex_axi.contracts.canonical import action_digest
from gortex_axi.discovery import Registration
from gortex_axi.tasks.runtime import TaskError,stamp,instant,TERMINAL
from franco.coordination.repository import one,CoordinationRepository,rows

START='franco.start_warm_intro.v1'
PURPOSE='gtm.warm_path'
RESOLVE='adam.search_people.v2';READ='adam.find_paths.v2';PREPARE='adam.prepare_intro.v2';GET='adam.get_intro.v1';EXECUTE='adam.execute_intro.v1'
ZERO=dict(max_child_calls=0,max_depth=0,max_external_actions=0,max_model_calls=0,max_input_tokens=0,max_output_tokens=0)


class WireDTO(DTO):
    def wire(self):return self.model_dump(mode='json')


class Selection(WireDTO):
    company_id:Id
    prospect_id:Id
    mission_id:Id
    goal:Annotated[str,Field(min_length=1,max_length=1000)]


class Started(WireDTO):
    status:Literal['started']
    workflow_id:Id
    root_task_id:Id
    phase:Annotated[str,Field(min_length=1,max_length=100)]
    waiting_reason:Annotated[str,Field(max_length=100)]|None


class WarmIntroductions:
    def __init__(self,service,client,*,sender_account_id,source_ids,remote_caller_id):
        self.service,self.state,self.policy,self.clock=service,service.state,service.policy,service.clock
        self.client,self.sender,self.sources,self.remote_caller=client,sender_account_id,frozenset(source_ids),remote_caller_id
        self.wakeup=asyncio.Event()
        edges={(START,n):Dependency(e,self.remote_caller) for n,e in [(RESOLVE,'read'),(READ,'read'),(PREPARE,'local_write'),(GET,'read'),(EXECUTE,'external_action')]}
        self.delegator=Delegator(self.policy,edges)
        if START not in self.service.registry._entries:self.register()
        self.state.warm_workflow_worker=self

    def scope(self,v):return Scope(accounts={v['company_id'],self.sender},sources=self.sources)
    def current(self,p,v):
        self.policy.authorize_control(p)
        return self.policy.authorize(p,START,PURPOSE,scope=self.scope(v),effect='local_write')
    def register(self):
        register_domain_contract(START,Selection,Started)
        cap=dict(name=START,summary='Admit one selected-account introduction workflow; independent exact review still required.',when_to_use='Configured owner adoption after separate enrollment.',effect='local_write',allowed_caller_classes=['owner'],implementation_status='implemented',availability='authorized',input_schema=START+'.input.schema.json',result_schema=START+'.result.schema.json',preconditions=['Selected enrolled account/current source scopes.','Explicit configured Adam peer and sender account.'],errors=['scope_denied','context_changed','budget_exhausted','account_active'],completion_means='Workflow admitted, not an introduction, delivery or business success.',does_not_imply=['Owner approval, provider execution or a meeting.'],implementation_tasks=['F-012'],examples={'request':'local','result':'local'})
        request=dict(version='axi.task.v1',request_id='warm',idempotency_key='warm',capability=START,purpose=PURPOSE,input=dict(company_id='account',prospect_id='target',mission_id='mission',goal='Synthetic research'),deadline_at='2027-01-01T00:00:00Z',budget=dict(ZERO,max_child_calls=32,max_depth=3,max_external_actions=1))
        async def handler(v,p,task_id):return await self.start(p,v.wire(),task_id)
        self.service.registry.register(Registration(cap,lambda v,p:None,request,dict(status='started',workflow_id='workflow',root_task_id='root',phase='path_search',waiting_reason=None),scope_resolver=self.scope,task_handler=handler))

    async def start(self,p,value,task_id):
        if self.service.rollout and self.service.rollout.availability(START)!='authorized':raise TaskError('admission_closed')
        v=Selection.model_validate(value).model_dump();self.current(p,v)
        context=await self.service.context.inspect(p,v['company_id'],v['prospect_id'])
        if context['context_status'] in {'blocked','unknown'} or context['coverage']['completeness']!='complete':raise TaskError('account_blocked')
        target=context['selected_targets'][0]
        claims=[c for c in target['identity_claims'] if c['kind']=='email' and c['validity']=='current']
        if len(claims)!=1:raise TaskError('identity_stale')
        key='warm_'+action_digest(dict(owner=p.owner_id,caller=p.caller_id,mission=v['mission_id']))[7:39]
        async with self.state.transaction() as db:
            repo=CoordinationRepository(db,self.state.owner_id)
            previous=await repo.load('franco.warm_workflows',key)
            if previous:
                if previous[1]['selection']!=v:raise TaskError('idempotency_conflict')
                return self.started(previous[1])
            selected=await one(db,'SELECT campaign_admission FROM prospects WHERE id=? AND company_id=?',(v['prospect_id'],v['company_id']))
            if not selected or selected[0] not in {'legacy_allowed','enrolled'}:raise TaskError('campaign_enrollment_required')
            owner=await repo.load('franco.workflow_owners',v['company_id'])
            if owner and owner[1].get('workflow_id'):raise TaskError('account_active')
            root=await repo.run_sync(self.service.runtime._row,task_id)
            request=json.loads(root['request']);snapshot=json.loads(root['snapshot'])
            await repo.run_sync(self.delegator.register_parent,p,task_id,START,PURPOSE,self.scope(v),snapshot['deadline_at'],json.loads(root['allowance']))
            doc=dict(workflow_id=key,root_task_id=task_id,principal=asdict(p),selection=v,email=claims[0]['value'],phase='target_resolution',waiting_reason=None,business_status='not_executed',generation=0,route=None,proposal=None,reservation_id=None,trace_id=request.get('trace_id',key),deadline_at=snapshot['deadline_at'],children=[],updated_at=stamp(self.clock.now()))
            await repo.put('franco.warm_workflows',key,doc)
            await repo.put('franco.workflow_owners',v['company_id'],{'workflow_id':key},expected_revision=owner[0] if owner else 0)
        self.wakeup.set();return self.started(doc)

    def started(self,doc):return Started(status='started',**{k:doc[k] for k in ['workflow_id','root_task_id','phase','waiting_reason']}).model_dump()
    async def get(self,p,key):
        async with self.state.transaction() as db:record=await CoordinationRepository(db,self.state.owner_id).load('franco.warm_workflows',key)
        if not record:raise TaskError('inaccessible_object',status=404)
        self.current(p,record[1]['selection'])
        if p.caller_id!=record[1]['principal']['caller_id']:raise PermissionError('Workflow owner mismatch')
        return record[1]

    async def request(self,doc,step,name,value,*,read_path=None,body=None):
        """Persist exact native intent/allocation before any configured-peer I/O."""
        step=doc['workflow_id']+':'+str(doc['generation'])+':'+step
        p=Principal(**doc['principal']);self.current(p,doc['selection'])
        async with self.state.transaction() as db:
            repo=CoordinationRepository(db,self.state.owner_id);old=await repo.load('franco.warm_requests',step)
            if old:
                intent=old[1]
                if intent['capability']!=name or intent['input_digest']!=action_digest(value):raise TaskError('idempotency_conflict')
            else:
                budget=dict(ZERO,max_child_calls=12 if name==PREPARE else 4 if name==EXECUTE else 0,max_depth=2 if name==PREPARE else 1 if name==EXECUTE else 0,max_external_actions=1 if name==EXECUTE else 0)
                if read_path:budget=dict(ZERO)
                try:allocation=await repo.run_sync(self.delegator.delegate,p,doc['root_task_id'],step,name,self.scope(doc['selection']),doc['deadline_at'],budget)
                except (PermissionError,ValueError):raise TaskError('budget_exhausted',recovery='request_review') from None
                request=dict(version='axi.task.v1',request_id=allocation['child_id'],idempotency_key=allocation['child_id'],capability=name,purpose=PURPOSE,input=value,deadline_at=doc['deadline_at'],budget=allocation['budget'],trace_id=doc['trace_id'])
                if read_path:request=dict(method='POST' if body is not None else 'GET',resource_path=read_path,purpose=PURPOSE,body=body)
                intent=dict(capability=name,input_digest=action_digest(value),request=request,allocation=allocation,child_task_id=None,result=None,read_path=read_path)
                await repo.put('franco.warm_requests',step,intent)
        entry=dict(step_ref=step,capability=name,allocation_ref=intent['allocation']['child_id'],child_task_id=intent['child_task_id'],input_digest=intent['input_digest'],result_ref=step)
        doc['children']=[v for v in doc['children'] if v['step_ref']!=step]+[entry]
        if read_path:
            # A durable monitor is a read of the same scoped resource, not a new
            # child task/fan-out allocation on every heartbeat poll.
            result=await self.client._request('POST' if body is not None else 'GET',read_path,body,params={'purpose':PURPOSE})
            async with self.state.transaction() as db:
                repo=CoordinationRepository(db,self.state.owner_id);fresh=await repo.load('franco.warm_requests',step);saved=fresh[1];saved['result']=result;await repo.put('franco.warm_requests',step,saved,expected_revision=fresh[0])
            return result
        if intent['result'] is not None:return intent['result']
        if intent['child_task_id'] is None:
            task=await self.client.submit_task(intent['request'])
            async with self.state.transaction() as db:
                repo=CoordinationRepository(db,self.state.owner_id);fresh=await repo.load('franco.warm_requests',step)
                saved=fresh[1];saved['child_task_id']=task['task_id'];await repo.put('franco.warm_requests',step,saved,expected_revision=fresh[0]);intent=saved
        entry['child_task_id']=intent['child_task_id']
        task=await self.client.get_task(intent['child_task_id'])
        if task['state'] not in TERMINAL:
            doc['waiting_reason']=(task.get('error') or {}).get('code') or task.get('waiting_reason') or 'adam_working';return None
        if task['state']!='completed':raise TaskError((task.get('error') or {}).get('code','dependency_unavailable'),recovery='request_review')
        result=result_model(name).model_validate(task['result']).wire()
        async with self.state.transaction() as db:
            repo=CoordinationRepository(db,self.state.owner_id);fresh=await repo.load('franco.warm_requests',step);saved=fresh[1];saved['result']=result;await repo.put('franco.warm_requests',step,saved,expected_revision=fresh[0])
        return result

    def preparation(self,doc):
        route=doc['route'];v=doc['selection']
        return dict(route_id=route['route_id'],route_revision=route['revision'],sender_account_id=self.sender,recipient_person_id=route['intermediary_person_ids'][0] if route['intermediary_person_ids'] else route['target_person_id'],channel='email',goal=v['goal'],company_id=v['company_id'],prospect_id=v['prospect_id'],mission_id=v['mission_id'],requested_ttl_seconds=120,handoff_mode='only_if_idle',release_policy='wait_for_reply')

    async def advance(self,doc):
        p=Principal(**doc['principal']);self.current(p,doc['selection'])
        if doc['phase']!='outcomes' and instant(doc['deadline_at'])<=self.clock.now():doc['waiting_reason']='workflow_deadline';return
        phase=doc['phase'];doc['waiting_reason']=None
        if phase=='target_resolution':
            selection={'target':{'email':doc['email']}}
            resolved=await self.request(doc,'resolve',RESOLVE,selection,read_path='/domain/v1/identity/resolve',body=selection)
            if not resolved['person_id']:doc['waiting_reason']=resolved['status'] or 'identity_review';return
            doc['target_person_id']=resolved['person_id'];doc['phase']='path_search';return
        if phase=='path_search':
            result=await self.request(doc,'paths',READ,dict(target={'person_id':doc['target_person_id']},max_hops=2,limit=1))
            if result is None:return
            if not result['routes']:
                doc.update(phase='complete',business_status='no_known_route');return
            doc['route']=result['routes'][0];doc['phase']='route_inspection';return
        if phase=='route_inspection':
            view=await self.request(doc,'route-view',READ,{'route_id':doc['route']['route_id']},read_path='/domain/v1/routes/'+quote(doc['route']['route_id'],safe=''))
            if view['route']!=doc['route']:raise TaskError('context_changed')
            doc['phase']='prepare';return
        if phase=='prepare':
            result=await self.request(doc,'prepare',PREPARE,self.preparation(doc))
            if result is None:return
            if result['status']!='prepared':doc['waiting_reason']=result['reasons'][0] if result['reasons'] else 'preparation_blocked';return
            doc.update(proposal=result['proposal'],reservation_id=result['reservation']['reservation_id'] if result['reservation'] else None,phase='owner_review',waiting_reason='owner_review');return
        if phase=='owner_review':
            if instant(doc['proposal']['expires_at'])<=self.clock.now():
                await self.request(doc,'renew-review',PREPARE,self.preparation(doc),read_path='/domain/v1/introductions/'+quote(doc['proposal']['proposal_id'],safe='')+'/renew-review',body=self.preparation(doc))
                doc.update(generation=doc['generation']+1,proposal=None,reservation_id=None,phase='prepare',waiting_reason='new_owner_review');return
            view=await self.request(doc,'proposal-view',GET,{'proposal_id':doc['proposal']['proposal_id']},read_path='/domain/v1/introductions/'+quote(doc['proposal']['proposal_id'],safe=''))
            if view['proposal']['state']=='rejected':doc.update(phase='owner_rejected',waiting_reason='release_unexecuted_hold');return
            if not view['approval'] or view['approval']['decision']!='approve':doc['waiting_reason']='owner_review';return
            if view['proposal']['action_digest']!=doc['proposal']['action_digest']:doc['proposal']=view['proposal'];doc['waiting_reason']='owner_review';return
            doc['proposal']=view['proposal'];doc['phase']='execute';return
        if phase=='execute':
            proposal=doc['proposal'];value={k:proposal[k] for k in ['proposal_id','action_id']}|{'proposal_revision':proposal['revision']}
            result=await self.request(doc,'execute',EXECUTE,value)
            if result is None:return
            if result['status']!='accepted':doc['waiting_reason']='reconciliation';return
            doc.update(phase='outcomes',business_status='introduction_requested',waiting_reason='qualifying_reply');return
        if phase=='outcomes':
            async with self.state.transaction() as db:
                row=await one(db,'SELECT * FROM account_reservations WHERE reservation_id=?',(doc['reservation_id'],))
                reservation=json.loads(row['document']) if row else None
            if row and row['reply_observed'] and row['settled']:
                result=await self.service.coordination.release(p,dict(reservation_id=reservation['reservation_id'],expected_epoch=reservation['epoch'],reason='qualifying reply; independent stop retained',paused_cold_disposition='keep_paused'))
                if result['status'] in {'released','already_released'}:doc.update(phase='complete',business_status='reply_observed',waiting_reason=None)
            else:doc['waiting_reason']='qualifying_reply'

    async def tick(self,key=None):
        async with self.state.transaction() as db:
            records=await rows(db,"SELECT record_id,payload FROM axi_records WHERE namespace='franco.warm_workflows' ORDER BY rowid LIMIT 100")
        for record in records:
            if key and record['record_id']!=key:continue
            async with self.state.transaction() as db:
                repo=CoordinationRepository(db,self.state.owner_id);stored=await repo.load('franco.warm_workflows',record['record_id']);doc=stored[1]
                if doc['phase']=='complete':continue
                old=await repo.load('franco.warm_claims',record['record_id'])
                if old and instant(old[1]['until'])>self.clock.now():continue
                token=uuid4().hex;await repo.put('franco.warm_claims',record['record_id'],{'token':token,'until':stamp(self.clock.now()+timedelta(seconds=30))},expected_revision=old[0] if old else 0)
            try:await self.advance(doc)
            except httpx.TransportError:doc['waiting_reason']='adam_unavailable'
            except (TaskError,PermissionError) as error:doc['waiting_reason']=error.code if isinstance(error,TaskError) else 'scope_denied'
            except Exception:doc['waiting_reason']='execution_failed'
            async with self.state.transaction() as db:
                repo=CoordinationRepository(db,self.state.owner_id);claim=await repo.load('franco.warm_claims',record['record_id'])
                if not claim or claim[1]['token']!=token:continue
                if instant(claim[1]['until'])<=self.clock.now():continue
                current=await repo.load('franco.warm_workflows',record['record_id'])
                if current[0]!=stored[0]:continue
                doc['updated_at']=stamp(self.clock.now());await repo.put('franco.warm_workflows',record['record_id'],doc,expected_revision=current[0])
                await repo.put('franco.warm_claims',record['record_id'],{'token':token,'until':stamp(self.clock.now())},expected_revision=claim[0])
                if doc['phase']=='complete':
                    owner=await repo.load('franco.workflow_owners',doc['selection']['company_id'])
                    if owner and owner[1]['workflow_id']==doc['workflow_id']:await repo.put('franco.workflow_owners',doc['selection']['company_id'],{'workflow_id':None},expected_revision=owner[0])

    def wake(self):self.wakeup.set()
    async def run(self,stop):
        while not stop.is_set():
            await self.tick();self.wakeup.clear()
            waking=asyncio.create_task(self.wakeup.wait());stopping=asyncio.create_task(stop.wait())
            try:await asyncio.wait([waking,stopping],timeout=30,return_when=asyncio.FIRST_COMPLETED)
            finally:
                waking.cancel();stopping.cancel();await asyncio.gather(waking,stopping,return_exceptions=True)
