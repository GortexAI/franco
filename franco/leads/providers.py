"""Immutable per-acquisition results and an explicit compatibility boundary."""
from dataclasses import dataclass
from typing import Any

@dataclass(frozen=True)
class Acquisition:
    records: tuple
    serving_provider: str
    outcome: str
    receipt: dict | None
    financial: dict | None
    coverage: str
    reason: str | None = None
    observed_at: str | None = None
    gateway_reference: dict | None = None


class ResearchProviders:
    def __init__(self,runner,principal,parent_task_id,list_id,revision,connections):
        self.runner=runner;self.principal=principal;self.parent_task_id=parent_task_id
        self.list_id=list_id;self.revision=revision;self.connections=dict(connections)
    async def acquire(self,step,operation,arguments,*,required_structured_filters=()):
        # No registered baseline SERP operation supports strict firmographics.
        if required_structured_filters:return Acquisition((),operation,'insufficient_coverage',None,None,'unknown','Mandatory structured filters require observed facts or a separately registered structured operation')
        if operation not in self.connections:return Acquisition((),operation,'unavailable',None,None,'unknown','No explicitly authorized connection')
        key=await self.runner.prepare(self.principal,self.parent_task_id,self.list_id,self.revision,step,operation,self.connections[operation],arguments)
        await self.runner.dispatch(key,self.principal)
        projection=await self.runner.reconcile(key,self.principal)
        if projection is None:return Acquisition((),operation,'pending',None,None,'pending','Native acquisition still pending')
        call=projection['call'];receipt=call['receipt'];reference=(receipt or {}).get('provider_evidence_ref','')
        outcome=next((kind for kind in ['dns_or_transport','rate_limit','access_denied','unsupported','provider_error','malformed'] if 'research:'+kind+':' in reference),call['result_state'])
        observed=min((page['observed_at'] for page in projection['pages']),default=None)
        reference={'action_id':call['action_id'],'plan_ref':call['plan']['plan_id'],'attempt_ref':call['attempt_id'],'receipt_ref':(receipt or {}).get('provider_evidence_ref'),'certainty':'settled' if not call['financial']['unresolved_reason'] else 'accepted' if call['state']=='accepted' else 'unknown','cost_projection':'settled' if not call['financial']['unresolved_reason'] else 'pending'}
        return Acquisition(tuple(row for page in projection['pages'] for row in page['records']),call['plan']['operation']['provider'],outcome,receipt,call['financial'],call['result_state'],None,observed,reference)


def verification_disposition(record):
    return {'valid':'verified','invalid':'invalid','catch_all':'risky','accept_all':'risky','unknown':'unknown'}.get(record['status'],'unknown')


from franco.collectors.discover import DiscoveryProvider,DiscoveryReceipt,Business

class GatewayDiscoveryProvider(DiscoveryProvider):
    """Install explicitly in the existing PROVIDERS registry for a planned run."""
    def __init__(self,key,providers,operation):self.key=key;self.providers=providers;self.operation=operation
    def configured(self,env):return self.operation in self.providers.connections
    async def fetch_result(self,client,env,query):
        from gortex_gateway.contracts import digest
        result=await self.providers.acquire('discovery:'+digest({'query':query.keyword()})[7:],self.operation,{'query':query.keyword()})
        records=tuple(Business(name=r['name'],domain=r['domain'],website=r['source_url'],source_url=r['source_url'],provider=result.serving_provider) for r in result.records)
        cost=(result.financial or {}).get('observed_usd_micros')
        if cost is None:cost=(result.financial or {}).get('calculated_usd_micros')
        return DiscoveryReceipt(records,result.serving_provider,None if cost is None else cost/1_000_000,'gateway receipt projection')
    async def fetch(self,client,env,query):return list((await self.fetch_result(client,env,query)).records)
