import asyncio
from datetime import datetime,timezone
from dataclasses import replace
from types import SimpleNamespace
import httpx
import pytest
from gortex_axi.config import FrozenClock
from gortex_axi.connectors.credentials import Tokens
from gortex_gateway.contracts import CallPlan,digest
from gortex_gateway.contracts.fixtures import plan
from gortex_gateway.adapters.research import descriptors,ResearchDirectAdapter
from franco.collectors.discover import DiscoveryProvider,DiscoveryQuery
from franco.leads.providers import ResearchProviders,verification_disposition


def adapter_plan(operation):
    d=next(d for d in descriptors(synthetic=True) if d.operation==operation)
    p=plan().wire();p.update(operation=d.wire(),arguments=d.examples[0],arguments_digest=digest(d.examples[0]),disclosure_fields=list(d.examples[0]),connection={**p['connection'],'provider':d.provider})
    return CallPlan.model_validate(p)


@pytest.mark.parametrize('status,expected',[(401,'access_denied'),(429,'rate_limit'),(451,'unsupported'),(503,'provider_error')])
def test_provider_error_meanings_are_not_empty_or_zero(status,expected):
    p=adapter_plan('serper.company_search')
    result=ResearchDirectAdapter(p.operation.operation,transport=httpx.MockTransport(lambda r:httpx.Response(status,json={})),clock=FrozenClock(datetime(2026,10,18,tzinfo=timezone.utc))).execute(p,'action','attempt',Tokens('fake-key'))
    assert expected in result['evidence'] and result['calculated_usd_micros'] is None and not result['chargeability_closed']


@pytest.mark.parametrize('status,disposition',[('valid','verified'),('invalid','invalid'),('catch_all','risky'),('unknown','unknown')])
def test_verification_distinct_from_source_address_and_role(status,disposition):
    p=adapter_plan('reoon.email_verify')
    def wire(request):
        assert request.url.params['key']=='fake-key' and request.url.params['email']==p.arguments['email']
        return httpx.Response(200,json={'status':status})
    result=ResearchDirectAdapter(p.operation.operation,transport=httpx.MockTransport(wire),clock=FrozenClock(datetime(2026,10,18,tzinfo=timezone.utc))).execute(p,'action','attempt',Tokens('fake-key'))
    assert verification_disposition(result['records'][0])==disposition
    assert result['records'][0]['relationship_evidence'] is False


def test_search_does_not_turn_query_into_observed_firmographics_and_transport_loss():
    p=adapter_plan('serper.company_search')
    def wire(req):
        assert req.method=='POST' and req.headers['X-API-KEY']=='fake-key'
        return httpx.Response(200,json={'organic':[{'title':'Synthetic A','link':'https://a.example.com'}]})
    adapter=ResearchDirectAdapter(p.operation.operation,transport=httpx.MockTransport(wire),clock=FrozenClock(datetime(2026,10,18,tzinfo=timezone.utc)))
    result=adapter.execute(p,'action','attempt',Tokens('fake-key'))
    assert result['records'][0]['employee_count'] is None and result['records'][0]['industry'] is None
    adapter.transport=httpx.MockTransport(lambda r:(_ for _ in ()).throw(httpx.ConnectError('synthetic DNS failure')))
    result=adapter.execute(p,'action','attempt',Tokens('fake-key'));assert 'dns_or_transport' in result['evidence'] and result['outcome']=='unknown'
    assert all(d.price.usd_micros_per_unit is None for d in descriptors())


@pytest.mark.asyncio
async def test_concurrent_legacy_provider_costs_are_per_request():
    class Provider(DiscoveryProvider):
        key='fake'
        async def fetch(self,client,env,q):
            self.last_cost=float(q.term);await asyncio.sleep(.01);return []
    provider=Provider()
    results=await asyncio.gather(*(provider.fetch_result(None,{},DiscoveryQuery(term=str(n))) for n in [1,2,3]))
    assert [r.observed_cost for r in results]==[1,2,3]
    assert provider.last_cost==0


@pytest.mark.asyncio
async def test_unsupported_filters_and_missing_connection_make_zero_calls():
    class Runner:
        async def prepare(self,*args):raise AssertionError('Must not make any call')
    providers=ResearchProviders(Runner(),None,'task','list',1,{})
    assert (await providers.acquire('search','serper.company_search',{'query':'synthetic'},required_structured_filters=['employee_count'])).outcome=='insufficient_coverage'
    assert (await providers.acquire('search','serper.company_search',{'query':'synthetic'})).outcome=='unavailable'


@pytest.mark.parametrize('operation,body',[
 ('serper.company_search',{'organic':[]}),
 ('serper.company_news',{'news':[{'title':'Synthetic event','link':'https://a.example.com/news','date':'undated'}]}),
 ('dataforseo.company_search',{'tasks':[{'status_code':20000,'result':[{'items':[{'type':'organic','title':'Synthetic A','url':'https://a.example.com'}]}]}]}),
 ('dataforseo.local_listings',{'tasks':[{'status_code':20000,'result':[{'items':[]}]}]}),
 ('osm.company_search',{'elements':[{'tags':{'name':'Synthetic A','website':'https://a.example.com'}}]}),
 ('hunter.domain_people',{'data':{'domain':'a.example.com','emails':[{'first_name':'Synthetic','last_name':'Person','position':'Researcher','value':'person@a.example.com'}]}}),
 ('hunter.domain_pattern',{'data':{'domain':'a.example.com','pattern':'{first}.{last}'}}),
 ('zerobounce.email_verify',{'status':'catch-all'}),
])
def test_all_baseline_mappings_use_bounded_fake_wire(operation,body):
    p=adapter_plan(operation);requests=[]
    def wire(req):requests.append(req);return httpx.Response(200,json=body)
    result=ResearchDirectAdapter(operation,transport=httpx.MockTransport(wire),clock=FrozenClock(datetime(2026,10,18,tzinfo=timezone.utc))).execute(p,'action','attempt',Tokens('fake-key'))
    assert len(requests)==1 and result['coverage']=='complete' and result['calculated_usd_micros']==10
