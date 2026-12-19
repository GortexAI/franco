"""Research service registration, sharing AXI admission and native task states."""
from gortex_axi.auth import Scope
from gortex_axi.discovery import Registration
from .contracts import install_contracts,descriptors
from .fixtures import examples,request
from .repository import LeadRepository

def result_scope(result):
    return Scope(resources={result.get('list_id') or result['plan']['list_id']},accounts={x['company_id'] for key in ['companies','people'] for x in result.get(key,[])},sources={x['source_id'] for key in ['evidence','news_document'] for x in result.get(key,[])})

def register(service,tenant_id,*,catalog=None,operation_versions=None):
    install_contracts();repo=LeadRepository(service.state,service.policy,service.clock,tenant_id,catalog=catalog,operation_versions=operation_versions)
    service.leads=repo
    repo.execution_available=service.research_enabled
    for descriptor in descriptors(service.research_enabled):
        name=descriptor['name'];i,o=examples()[name]
        async def run(value,principal,name=name):return await handle(service,name,value.wire(),principal,'research')
        async def task_run(value,principal,task_id,name=name):
            import json
            from franco.coordination.repository import CoordinationRepository
            async with service.state.transaction() as db:
                row=await CoordinationRepository(db,service.state.owner_id).run_sync(service.runtime._access,task_id,principal)
                purpose=json.loads(row['request'])['purpose']
            return await handle(service,name,value.wire(),principal,purpose,task_id)
        planned=descriptor['implementation_status']=='planned'
        service.registry.register(Registration(descriptor,None if planned else run,request(name,i),o,
          scope_resolver=lambda value:Scope(resources={value['list_id']}),task_handler=None if planned else task_run,
          result_scope_resolver=result_scope))

async def handle(service,name,value,principal,purpose,task_id=None):
    if name=='franco.plan_lead_list.v1':return await service.leads.plan(principal,value,purpose,task_id)
    if name=='franco.get_lead_list.v1':return await service.leads.get(principal,value,purpose)
    if name=='franco.promote_leads.v1':return await service.leads.promote(principal,value,purpose)
    if name=='franco.build_lead_list.v1' and service.workflow is not None:
        if task_id is None:raise ValueError('Durable native build parent required')
        return await service.workflow.run(principal,value['list_id'],value['plan_revision'],task_id)
    raise ValueError('Build remains unavailable pending F-016/F-019')
