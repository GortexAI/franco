"""Durable native gateway intents in Franco's async owner transaction.

Money appears only as an attributed projection of gateway records. No local
balance, release-on-timeout or provider retry is implemented here.
"""
import json
from datetime import timedelta
from gortex_axi.auth import Scope,Delegator
from gortex_axi.auth.delegation import Dependency
from gortex_axi.contracts import TaskRequest
from gortex_axi.messaging.events import AsyncInbox
from gortex_axi.tasks.runtime import TaskError,TERMINAL,instant,stamp
from gortex_gateway.contracts import PlanInput,ExecuteInput,CallInput,ResultInput,PlanResult,digest
from franco.coordination.repository import CoordinationRepository,one,rows

COMMANDS='franco.gateway_commands'
PROJECTIONS='franco.gateway_projections'


class GatewayRunner:
    def __init__(self,service,client,*,gateway_caller_id):
        self.service=service;self.repo=service.leads;self.state=service.state
        self.client=client;self.gateway_caller_id=gateway_caller_id
        self.delegator=Delegator(service.policy,{('franco.build_lead_list.v1','gateway.execute_call.v1'):Dependency('external_action','owned-gateway')})
        self.inbox=AsyncInbox(self.state.owner_id,{'owned-gateway'})

    async def prepare(self,principal,parent_task_id,list_id,revision,step_id,operation,connection_id,arguments):
        fingerprint=digest({'list':list_id,'revision':revision,'step':step_id,'operation':operation,'connection':connection_id,'arguments':arguments})
        key='acquire_'+digest({'list':list_id,'revision':revision,'step':step_id})[7:]
        async with self.state.transaction() as db:
            store=CoordinationRepository(db,self.state.owner_id)
            plan=await self.repo.current(db,principal,'research',list_id,revision)
            await self.repo.execution_review(db,plan)
            self.repo.native(principal,'franco.build_lead_list.v1','research',list_id)
            task=await one(db,'SELECT * FROM axi_tasks WHERE task_id=?',(parent_task_id,))
            if not task or (task['owner_id'],task['caller_id'])!=(principal.owner_id,principal.caller_id):raise PermissionError('Parent task denied')
            request=json.loads(task['request']);snapshot=json.loads(task['snapshot'])
            if request['capability']!='franco.build_lead_list.v1' or request['input']!={'list_id':list_id,'plan_revision':revision}:raise PermissionError('Exact native build parent required')
            prior=await store.load(COMMANDS,key)
            if prior:
                if prior[1]['fingerprint']!=fingerprint:raise TaskError('idempotency_conflict')
                return key
            if snapshot['state'] in TERMINAL or instant(snapshot['deadline_at'])<=self.service.clock.now():raise TaskError('invalid_transition')
            connection=next((c for c in plan.connections if c.connection_id==connection_id),None)
            if operation not in plan.operations or connection is None or not set(arguments)<=set(plan.disclosure_fields):raise PermissionError('Research disclosure/operation denied')
            allowance=json.loads(task['allowance'])
            if allowance['max_external_actions']<1:raise TaskError('budget_exhausted')
            existing=await rows(db,"SELECT payload FROM axi_records WHERE namespace=?",(COMMANDS,))
            if sum(json.loads(r[0])['list_id']==list_id and json.loads(r[0])['revision']==revision for r in existing)>=plan.max_calls:raise TaskError('budget_exhausted')
            scope=Scope(accounts={c.account_id for c in plan.connections},resources=set(plan.operations)|{list_id})
            if not await store.load('axi.parents',parent_task_id):
                await store.run_sync(self.delegator.register_parent,principal,parent_task_id,'franco.build_lead_list.v1','research',scope,snapshot['deadline_at'],allowance)
            child_budget=dict(allowance,max_external_actions=1,max_child_calls=0,max_model_calls=0,max_input_tokens=0,max_output_tokens=0)
            child=await store.run_sync(self.delegator.delegate,principal,parent_task_id,step_id,'gateway.execute_call.v1',Scope(accounts={connection.account_id},resources={operation}),snapshot['deadline_at'],child_budget)
            plan_request=self.client.request('plan_call',PlanInput(operation=operation,version=self.repo.operation_versions[operation],connection_id=connection_id,arguments=arguments,run_id=list_id),key=key+':plan',deadline=snapshot['deadline_at'],budget=child['budget'])
            document={'fingerprint':fingerprint,'parent_task_id':parent_task_id,'list_id':list_id,'revision':revision,'step_id':step_id,'operation':operation,'connection':connection.wire(),'arguments':arguments,'child_id':child['child_id'],'budget':child['budget'],'plan_request':plan_request,'execute_request':None,'task_id':None,'action_id':None,'started':False,'cancel_requested':False}
            await store.put(COMMANDS,key,document)
            now=stamp(self.service.clock.now())
            await store.append_event({'event_id':key,'schema_version':'axi.event.v1','producer_id':'franco','event_type':'franco.research.intent','aggregate_type':'research_list','aggregate_id':list_id,'aggregate_revision':len(existing)+1,'sequence':len(existing)+1,'occurred_at':now,'observed_at':now,'resource_refs':[list_id],'payload':{'child_id':child['child_id']}})
            return key

    async def load(self,key):
        async with self.state.transaction() as db:
            record=await CoordinationRepository(db,self.state.owner_id).load(COMMANDS,key)
            if record is None:raise TaskError('inaccessible_object',status=404)
            return record[1]

    async def update(self,key,mutate):
        async with self.state.transaction() as db:
            store=CoordinationRepository(db,self.state.owner_id);revision,document=await store.load(COMMANDS,key)
            mutate(document);await store.put(COMMANDS,key,document,expected_revision=revision)
            return document

    async def check_caller(self,command,principal):
        self.repo.native(principal,'franco.get_lead_list.v1','research',command['list_id'])
        async with self.state.read_snapshot() as db:
            task=await one(db,'SELECT owner_id,caller_id FROM axi_tasks WHERE task_id=?',(command['parent_task_id'],))
            if task is None or tuple(task)!=(principal.owner_id,principal.caller_id):raise PermissionError('Original acquisition caller required')

    async def dispatch(self,key,principal):
        command=await self.load(key)
        await self.check_caller(command,principal)
        async with self.state.transaction() as db:
            task=await one(db,'SELECT snapshot FROM axi_tasks WHERE task_id=?',(command['parent_task_id'],))
            active=json.loads(task[0])['state'] not in TERMINAL
            if not command['started']:
                local_plan=await self.repo.current(db,principal,'research',command['list_id'],command['revision'])
                await self.repo.execution_review(db,local_plan)
                if not active or command['cancel_requested']:return None
                grant=self.repo.native(principal,'franco.build_lead_list.v1','research',command['list_id'])
                if grant.limits['max_external_actions']<1:raise TaskError('budget_exhausted')
        if command['execute_request'] is None:
            snapshot=await self.client.recover(command['plan_request']);done=await self.client.wait(snapshot.task_id)
            if done.state!='completed':return None
            planned=PlanResult.model_validate(self.client.result(done).wire());p=planned.plan
            async with self.state.transaction() as db:
                local=await self.repo.current(db,principal,'research',command['list_id'],command['revision'])
                if p.owner_id!=self.state.owner_id or p.caller_id!=self.gateway_caller_id or p.purpose!='research' or p.arguments!=command['arguments'] or p.connection.wire()!=command['connection'] or digest(p.operation.wire())!=local.operation_digests[command['operation']] or p.model_budget!='no_model_work':raise PermissionError('Gateway exact plan changed')
                execute=self.client.request('execute_call',ExecuteInput(plan_id=p.plan_id,authorization_id=local.gateway_authorization_ref,action_id=planned.action_id),key=key+':execute',deadline=command['plan_request']['deadline_at'],budget=command['budget'])
            command=await self.update(key,lambda d:d.update(execute_request=execute,action_id=planned.action_id))
        # This marker commits BEFORE RPC. Cancellation/expiry cannot turn an
        # uncertain admission into unused allowance or a new action identity.
        async with self.state.transaction() as db:
            store=CoordinationRepository(db,self.state.owner_id);rev,current=await store.load(COMMANDS,key)
            task=await one(db,'SELECT snapshot FROM axi_tasks WHERE task_id=?',(current['parent_task_id'],))
            if not current['started']:
                local=await self.repo.current(db,principal,'research',current['list_id'],current['revision'])
                await self.repo.execution_review(db,local)
                grant=self.repo.native(principal,'franco.build_lead_list.v1','research',current['list_id'])
                if grant.limits['max_external_actions']<1:raise TaskError('budget_exhausted')
                if current['cancel_requested'] or json.loads(task[0])['state'] in TERMINAL:return None
                current['started']=True;await store.put(COMMANDS,key,current,expected_revision=rev)
        snapshot=await self.client.recover(command['execute_request'])
        await self.update(key,lambda d:d.update(task_id=snapshot.task_id))
        latest=await self.load(key)
        if not active or latest['cancel_requested']:await self.client.cancel(snapshot.task_id)
        return snapshot

    async def reconcile(self,key,principal):
        command=await self.load(key)
        # Scope-check the local list even during maintenance of a cancelled task.
        await self.check_caller(command,principal)
        if command['task_id'] is None:
            if not command['started']:return None
            snapshot=await self.dispatch(key,principal)
            if snapshot is None:return None
            command=await self.load(key)
        admitted=await self.client.get(command['task_id'])
        if not admitted.action_refs:
            if admitted.state in {'failed','cancelled','expired'}:raise TaskError('gateway_admission_denied',recovery='request_review')
            return None # admission is still unknown; never infer unused exposure
        command=await self.update(key,lambda d:d.update(read_sequence=d.get('read_sequence',0)+1))
        options=dict(deadline=stamp(self.service.clock.now()+timedelta(seconds=120)),budget=dict(command['budget'],max_external_actions=0))
        # Read keys are revisioned; their completed snapshots must not freeze an
        # old pending observation forever. This spends no provider allowance.
        version=command['read_sequence']
        get=await self.client.get_call(CallInput(action_id=command['action_id']),key=key+':get:'+str(version),**options)
        done=await self.client.wait(get.task_id)
        if done.state!='completed':return None
        call=self.client.result(done)
        if call.action_id!=command['action_id']:raise TaskError('receipt_binding_conflict')
        pages=[]
        for page_id in call.page_ids:
            submitted=await self.client.get_result(ResultInput(action_id=call.action_id,page_id=page_id),key=key+':page:'+page_id+':'+str(version),**options)
            result=await self.client.wait(submitted.task_id)
            if result.state=='completed':pages.append(self.client.result(result).page.wire())
        events=await self.client.events(command['task_id'])
        async with self.state.transaction() as db:
            store=CoordinationRepository(db,self.state.owner_id)
            async def apply(db,event):return None
            for event in events['events']:await self.inbox.receive(db,event,'owned-gateway',apply)
            previous=await store.load(PROJECTIONS,key)
            order=[call.financial.settlement_revision,len(call.page_ids),(call.receipt or {}).get('receipt_revision',0)]
            projection={'call':call.wire(),'pages':pages,'version':order,'source':'gateway receipt projection; not spendable','model_spend':'unavailable'}
            if not previous or order>previous[1]['version']:await store.put(PROJECTIONS,key,projection,expected_revision=previous[0] if previous else 0)
        if events['events']:await self.client.acknowledge(command['task_id'],events['events'][-1]['sequence'])
        return projection

    async def cancel(self,key,principal):
        command=await self.load(key);await self.check_caller(command,principal)
        await self.update(key,lambda d:d.update(cancel_requested=True))
        if command['task_id']:await self.client.cancel(command['task_id'])
