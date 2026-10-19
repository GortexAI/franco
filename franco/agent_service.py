"""Opt-in native Franco service; domain work uses the existing async owner DB."""
import asyncio
from copy import deepcopy
import json
from gortex_axi.auth import Scope
from gortex_axi.config import RuntimeConfig
from gortex_axi.discovery import Registry,Registration
from gortex_axi.contracts.schema import CAPABILITIES,DATA
from gortex_axi.http.app import create_app
from gortex_axi.tasks import Runtime,TaskError
from gortex_axi.workers import Worker
from franco.events import DomainEvents
from franco.coordination.context import AccountContext
from franco.coordination.repository import one

class FrancoService:
    def __init__(self,state,policy,clock,*,tenant_id=None,research_catalog=None,operation_versions=None,research_client=None,research_operator=None,gateway_caller_id=None,research_connections=None,approval_source=None):
        if not state.owner_id:raise ValueError('Explicit initialized security owner required')
        self.state=state;self.policy=policy;self.clock=clock;self.registry=Registry('franco',policy)
        self.rollout=None
        self.operations=None
        self.warm_workflows=None
        self.workflow=None;self.research_enabled=research_client is not None
        self.runtime=Runtime(RuntimeConfig(owner_id=state.owner_id,database_path=state.db_path,journal_mode='wal',busy_attempts=10,busy_delay_ms=100),self.registry,clock=clock)
        self.events=DomainEvents(state,policy,clock);self.context=AccountContext(state,policy,clock);
        from franco.coordination.service import AccountControl
        self.coordination=AccountControl(state,policy,clock,self.events)
        for name in ['franco.list_targets.v1','franco.account_context.v2','franco.get_reservation.v1','franco.list_events.v1','franco.reserve_account.v1','franco.renew_reservation.v1','franco.release_reservation.v1']:self.register(name)
        self.permits=None
        if approval_source is not None:
            from franco.coordination.permits import Permits,AUTHORIZE,RECEIPT
            self.permits=Permits(self.coordination,approval_source)
            self.state.introduction_reply_source=approval_source
            for name in [AUTHORIZE,RECEIPT]:self.register(name)
        if tenant_id:
            from franco.leads.service import register
            register(self,tenant_id,catalog=research_catalog,operation_versions=operation_versions)
            if research_client is not None:
                if research_operator is None or gateway_caller_id is None:raise ValueError('Explicit research owner and gateway peer binding required')
                from franco.leads.runner import LeadWorkflow
                self.workflow=LeadWorkflow(self,research_client,research_operator,gateway_caller_id=gateway_caller_id,connections=research_connections or {})
    def configure_rollout(self,stage='context',**options):
        from franco.coordination.rollout import Rollout
        if self.rollout is not None:raise ValueError('Rollout already configured')
        return Rollout(self,stage,**options)
    def configure_operations(self,*,reconciler=None):
        from franco.operations import Operations
        if self.operations is not None:raise ValueError('Operations already configured')
        self.operations=Operations(self,reconciler=reconciler)
        return self.operations
    def configure_warm_workflows(self,client,*,sender_account_id,source_ids,remote_caller_id):
        from franco.workflows.warm_intro import WarmIntroductions
        if self.warm_workflows is not None:raise ValueError('Warm workflow already configured')
        self.warm_workflows=WarmIntroductions(self,client,sender_account_id=sender_account_id,source_ids=source_ids,remote_caller_id=remote_caller_id)
        return self.warm_workflows
    def register(self,name):
        cap=deepcopy(CAPABILITIES[name]);cap.update(implementation_status='implemented',availability='authorized')
        file=name.replace('.','_');request=json.loads(DATA.joinpath('contracts/examples/'+file+'.request.json').read_text());result=json.loads(DATA.joinpath('contracts/examples/'+file+'.result.json').read_text())
        async def handler(value,principal):return await self.handle(name,value.wire(),principal,'gtm.warm_path')
        async def task_handler(value,principal,task_id):
            from franco.coordination.repository import CoordinationRepository
            async with self.state.transaction() as db:
                row=await CoordinationRepository(db,self.state.owner_id).run_sync(self.runtime._access,task_id,principal)
                request=json.loads(row['request'])
            return await self.handle(name,value.wire(),principal,request['purpose'],task_id=task_id)
        self.registry.register(Registration(cap,handler,request,result,scope_resolver=lambda v,n=name:self.scope(n,v),task_handler=task_handler,result_scope_resolver=self.result_scope))
    @staticmethod
    def result_scope(value):
        accounts=set()
        if value.get('company_id'):accounts.add(value['company_id'])
        accounts.update(t['company_id'] for t in value.get('targets',[]))
        for event in value.get('events',[]):accounts.update(event['resource_refs'])
        if value.get('reservation'):accounts.add(value['reservation']['company_id'])
        if value.get('permit'):accounts.update([value['permit']['company_id'],value['permit']['connector_account_id']])
        return Scope(accounts=accounts)
    def scope(self,name,value):
        if 'company_id' in value:return Scope(accounts={value['company_id']}|({value['connector_account_id']} if value.get('connector_account_id') else set()))
        if name=='franco.record_action_receipt.v1':
            db=self.runtime.open()
            try:
                row=db.execute("SELECT payload FROM axi_records WHERE namespace='franco.account_permits' AND record_id=?",(value['action_id'],)).fetchone()
                if not row:raise TaskError('inaccessible_object',status=404)
                permit=json.loads(row[0])['permit'];return Scope(accounts={permit['company_id'],permit['connector_account_id']})
            finally:db.close()
        if 'company_ids' in value:return Scope(accounts=set(value['company_ids']))
        if 'reservation_id' in value:
            db=self.runtime.open()
            try:
                row=db.execute('SELECT company_id FROM account_reservations WHERE reservation_id=?',(value['reservation_id'],)).fetchone()
                if not row:raise TaskError('inaccessible_object',status=404)
                return Scope(accounts={row[0]})
            finally:db.close()
        return Scope()
    async def handle(self,name,value,principal,purpose,*,task_id=None):
        if self.rollout:await self.rollout.before(principal,name,value)
        if name=='franco.list_targets.v1':return await self.context.list_targets(principal,value,purpose)
        if name=='franco.account_context.v2':return await self.context.inspect(principal,value['company_id'],value.get('prospect_id'),purpose=purpose)
        if name=='franco.list_events.v1':return await self.events.read(principal,purpose,**value)
        if name=='franco.get_reservation.v1':
            async with self.state.transaction() as db:
                row=await one(db,'SELECT company_id,document FROM account_reservations WHERE reservation_id=?',(value['reservation_id'],))
                if not row:raise TaskError('inaccessible_object',status=404)
                self.context.authorize(principal,name,purpose,[row['company_id']])
                from gortex_axi.tasks.runtime import stamp
                return {'status':'retrieved','observed_at':stamp(self.clock.now()),'reservation':json.loads(row['document']),'reasons':[]}
        if self.permits and name=='franco.authorize_action.v1':return await self.permits.authorize(principal,value,purpose)
        if self.permits and name=='franco.record_action_receipt.v1':
            from franco.coordination.receipts import record
            return await record(self.permits,principal,value,purpose)
        if self.coordination:return await self.coordination.native(name,value,principal,purpose,task_id)
        raise TaskError('unsupported_capability')
    def application(self,auth):
        from franco.leads.worker import LeadLane
        lane=LeadLane(self) if self.workflow else None
        if self.warm_workflows:
            from franco.workflows.worker import WorkflowLanes
            lane=WorkflowLanes(self.warm_workflows,lane)
        app=create_app(self.runtime,auth,worker=Worker(self.runtime,'franco-worker'),action_worker=lane)
        if self.operations:
            from franco.operations import routes
            routes(app,self.operations,auth)
        return app
    def research_control_application(self,auth):
        from franco.leads.control import create_research_control_app
        return create_research_control_app(self,auth)
