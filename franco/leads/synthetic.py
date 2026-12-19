"""Public fake-only two-service research fixture. No credential discovery."""
import argparse,asyncio,json,sqlite3
from datetime import datetime,timezone
from pathlib import Path
import httpx
from gortex_axi.auth import Policy,Grant,Principal,Scope,TokenAuthenticator
from gortex_axi.config import FrozenClock,RuntimeConfig,Clock
from gortex_axi.connectors.credentials import SecretFileStore,Tokens
from gortex_gateway.contracts import CONTRACTS as GATEWAY_CONTRACTS,ResearchSpendAuthorization,digest
from gortex_gateway.catalog import Catalog
from gortex_gateway.service import Gateway
from gortex_gateway.execution import DispatchFence
from gortex_gateway.adapters.research import descriptors,ResearchDirectAdapter
from gortex_gateway.sdk import GatewayClient
from franco.state import StateManager
from franco.agent_service import FrancoService
from franco.models.company import Company
from .contracts import CONTRACTS
from .models import ResearchAuthorization
from .fixtures import icp

TIME='2026-10-18T00:00:00Z';EXPIRY='2099-01-01T00:00:00Z'
TOKEN='public-franco-research-peer';OWNER_TOKEN='public-franco-research-owner';GATEWAY_TOKEN='public-franco-gateway-peer'
OPS=['serper.company_search','hunter.domain_people','reoon.email_verify','serper.company_news']
BUDGET={'max_child_calls':20,'max_depth':3,'max_external_actions':10,'max_model_calls':0,'max_input_tokens':0,'max_output_tokens':0}
def clock():return FrozenClock(datetime(2026,10,18,tzinfo=timezone.utc))
def catalog():return Catalog([d for d in descriptors(synthetic=True) if d.operation in OPS],installed_adapters=OPS)
def connection_id(operation):return 'connection-'+operation.split('.')[0]
def account_id(operation):return 'provider-'+operation.split('.')[0]

class ProviderJournal:
    def __init__(self,path,*,mode='normal'):
        self.path=str(path);self.mode=mode
        with sqlite3.connect(self.path) as db:db.execute('CREATE TABLE IF NOT EXISTS requests (sequence INTEGER PRIMARY KEY,provider TEXT NOT NULL,operation TEXT NOT NULL,arguments TEXT NOT NULL,usd_micros INTEGER NOT NULL)')
    def handle(self,request):
        host=request.url.host
        provider='serper' if host=='google.serper.dev' else 'hunter' if host=='api.hunter.io' else 'reoon'
        payload=json.loads(request.content) if request.content else {k:v for k,v in request.url.params.items() if k not in {'api_key','key'}}
        operation='news' if request.url.path.endswith('/news') else 'search' if provider=='serper' else 'people' if provider=='hunter' else 'verify'
        with sqlite3.connect(self.path) as db:db.execute('INSERT INTO requests(provider,operation,arguments,usd_micros) VALUES (?,?,?,10)',(provider,operation,json.dumps(payload,sort_keys=True)))
        if self.mode=='malformed' and provider=='hunter':return httpx.Response(200,json={'data':'invalid'})
        if self.mode=='lost' and provider=='hunter':raise httpx.ReadTimeout('Synthetic post-acceptance unknown; no safe replacement')
        if self.mode=='rate' and provider=='reoon':return httpx.Response(429,json={'error':'synthetic quota'})
        if provider=='serper':
            body={'news':[{'title':'Namesake company event','link':'https://namesake.example.com/news','date':'2020-01-01'}]} if operation=='news' else {'organic':[{'title':'Synthetic '+letter.upper(),'link':'https://'+letter+'.example.com'} for letter in ['a','b','c']]}
        elif provider=='hunter':
            domain=payload['domain'];assert domain=='a.example.com','Rejected/unknown companies must make zero contact calls'
            body={'data':{'domain':domain,'emails':[{'first_name':'Synthetic','last_name':'Valid','position':'Researcher','value':'valid@'+domain},{'first_name':'Synthetic','last_name':'Catchall','position':'Researcher','value':'risky@'+domain}]}}
        else:body={'status':'catch_all' if payload['email'].startswith('risky@') else 'valid'}
        return httpx.Response(200,json=body)
    def counts(self):
        with sqlite3.connect(self.path) as db:return {'requests':db.execute('SELECT COUNT(*) FROM requests').fetchone()[0],'synthetic_usd_micros':db.execute('SELECT COALESCE(SUM(usd_micros),0) FROM requests').fetchone()[0],'operations':dict(db.execute('SELECT operation,COUNT(*) FROM requests GROUP BY operation'))}

def build_gateway(base,*,mode='normal',wall_clock=False):
    base=Path(base);base.mkdir(parents=True,exist_ok=True);time=Clock() if wall_clock else clock()
    names={'gateway.'+s+'.v1' for s in GATEWAY_CONTRACTS};scope=Scope(accounts={account_id(o) for o in OPS},resources=set(OPS))
    grants=[Grant('g-'+name,'owner',name,names,{'research'},{'read','local_write','external_action'},scope,datetime(2099,1,1,tzinfo=timezone.utc),BUDGET,caller_classes={role}) for name,role in [('franco','peer'),('operator','owner'),('executor','executor')]]
    peer,owner,executor=[Principal('owner',g.caller_id,g.grant_id,1,next(iter(g.caller_classes)),'control' if g.caller_id=='operator' else 'worker') for g in grants]
    gateway=Gateway(RuntimeConfig(owner_id='owner',database_path=str(base/'gateway.db'),journal_mode='wal',busy_attempts=10,busy_delay_ms=10),Policy(grants,time),catalog(),SecretFileStore(base/'fake-secrets'),clock=time);gateway.initialize()
    for provider in ['serper','hunter','reoon']:
        with gateway.runtime.transaction() as tx:exists=tx.execute('SELECT 1 FROM gateway_connections WHERE connection_id=?',('connection-'+provider,)).fetchone()
        if not exists:gateway.connections.enroll(owner,connection_id='connection-'+provider,account_id='provider-'+provider,provider=provider,provider_account_id='synthetic-'+provider,operations=[o for o in OPS if o.startswith(provider+'.')],scopes=['research'],tokens=Tokens('fake-'+provider+'-key'),expires_at=EXPIRY)
    gateway.planner.create_authorization(owner,ResearchSpendAuthorization(authorization_id='gateway-auth',owner_id='owner',caller_id='franco',grant_id='g-franco',grant_revision=1,purpose='research',run_id='list-a',operations=OPS,connection_ids=sorted({connection_id(o) for o in OPS}),disclosure_fields=['query','domain','email'],max_calls=20,usd_micros=200,model_budget='no_model_work',model_authorization_ref=None,expires_at=EXPIRY).wire())
    for kind,binding in [('owner','owner'),('caller','franco'),('purpose','research'),('run','list-a')]+[('provider_account',provider+':synthetic-'+provider) for provider in ['serper','hunter','reoon']]:gateway.planner.set_limit(owner,kind,binding,200,20)
    journal=ProviderJournal(base/'independent-provider.db',mode=mode)
    providers={operation:ResearchDirectAdapter(operation,transport=httpx.MockTransport(journal.handle),clock=time) for operation in OPS}
    app=gateway.application(TokenAuthenticator({GATEWAY_TOKEN:peer}),executor_principal=executor,providers=providers,fence=DispatchFence(base/'retained-fence'))
    return gateway,app,owner,journal

async def build_franco(database,gateway_endpoint,*,transport=None,wall_clock=False):
    time=Clock() if wall_clock else clock();state=StateManager(str(database),owner_id='owner',clock=time);await state.init_db()
    for letter in ['a','b','c']:
        if await state.get_company('account-'+letter) is None:await state.add_company(Company(id='account-'+letter,name='Synthetic '+letter.upper(),domain=letter+'.example.com',source='synthetic'))
    scope=Scope(accounts={'account-a','account-b','account-c'}|{account_id(o) for o in OPS},sources={'synthetic-source','gateway:hunter.domain_people'},resources={'list-a'}|set(OPS))
    names=set(CONTRACTS)|{'gateway.execute_call.v1'}
    grants=[Grant('g-'+name,'owner',name,names,{'research'},{'read','local_write','external_action'},scope,datetime(2099,1,1,tzinfo=timezone.utc),BUDGET,caller_classes={role}) for name,role in [('peer-a','peer'),('operator','owner')]]
    peer,owner=[Principal('owner',g.caller_id,g.grant_id,1,next(iter(g.caller_classes)),'control' if g.caller_id=='operator' else 'worker') for g in grants]
    client=GatewayClient(gateway_endpoint,GATEWAY_TOKEN,transport=transport)
    service=FrancoService(state,Policy(grants,time),time,tenant_id='synthetic-tenant',research_catalog=catalog(),operation_versions={o:'1' for o in OPS},research_client=client,research_operator=owner,gateway_caller_id='franco',research_connections={o:connection_id(o) for o in OPS})
    from gortex_gateway.contracts import ConnectionRef
    connections=[ConnectionRef(connection_id='connection-'+p,account_id='provider-'+p,provider=p,revision=1) for p in ['serper','hunter','reoon']]
    await service.leads.install_authorization(owner,ResearchAuthorization(authorization_id='research-auth',revision=1,owner_id='owner',tenant_id='synthetic-tenant',caller_id='peer-a',grant_id='g-peer-a',grant_revision=1,purpose='research',list_ids=['list-a'],allowed_input_fields=['query','roles'],disclosure_fields=['query','domain','email','identity','company','news'],operations=OPS,connections=connections,max_calls=10,gateway_budget_plan_ref='synthetic-data-budget1',gateway_authorization_ref='gateway-auth',expires_at=EXPIRY).wire())
    for letter in ['a','b','c']:
        cid='company:account-'+letter
        facts=[{'evidence_id':'industry-'+letter,'revision':1,'company_candidate_id':cid,'field':'industry','value':'retail' if letter=='b' else 'software','source_id':'synthetic-source','provenance':'operator_confirmed','observed_at':TIME,'expires_at':EXPIRY,'disclosure_fields':['company']}]
        if letter!='c':facts.append({**facts[0],'evidence_id':'employees-'+letter,'field':'employee_count','value':30})
        identity={**facts[0],'evidence_id':'company-identity-'+letter,'field':'identity','value':letter+'.example.com'};facts.append(identity)
        documents=[]
        if letter=='a':
            content='Synthetic A opened its new research center.'
            documents=[{'artifact_id':'news-a','revision':1,'company_candidate_id':cid,'company_domain':'a.example.com','company_name':'Synthetic A','url':'https://a.example.com/news','published_at':'2026-10-17T00:00:00Z','observed_at':TIME,'expires_at':EXPIRY,'source_id':'synthetic-source','provenance':'operator_confirmed','identity_evidence_digest':digest(identity),'content':content,'claim':content,'content_hash':digest({'content':content})}]
        await service.leads.enroll_observed_company(owner,'account-'+letter,facts,documents)
    app=service.application(TokenAuthenticator({TOKEN:peer}))
    return service,app,peer,owner

def plan_input():
    return {'list_id':'list-a','expected_revision':0,'authorization_id':'research-auth','icp':icp(),'inputs':{'query':'synthetic','roles':'Researcher'},'disclosure_fields':['query','domain','email','identity','company','news'],'operations':OPS,'connections':[{'connection_id':'connection-'+p,'account_id':'provider-'+p,'provider':p,'revision':1} for p in ['serper','hunter','reoon']],'max_calls':10}

class LoseAdmissionAck(httpx.AsyncBaseTransport):
    """Synthetic fault: retain one successful response at peer, lose its ack."""
    def __init__(self,marker):self.marker=Path(marker)
    async def handle_async_request(self,request):
        async with httpx.AsyncHTTPTransport(retries=0) as wire:
            response=await wire.handle_async_request(request)
            await response.aread()
        if request.method=='POST' and b'gateway.execute_call.v1' in request.content and response.status_code in {200,202} and not self.marker.exists():
            try:
                with self.marker.open('x') as out:out.write(request.content.decode())
            except FileExistsError:pass
            else:raise httpx.ReadTimeout('Synthetic lost successful admission acknowledgement')
        return response

def main():
    parser=argparse.ArgumentParser();parser.add_argument('kind',choices=['gateway','franco','control']);parser.add_argument('--directory',required=True);parser.add_argument('--port',required=True,type=int);parser.add_argument('--gateway-endpoint',default='http://127.0.0.1:8762');parser.add_argument('--lose-admission-ack',action='store_true');parser.add_argument('--mode',choices=['normal','lost','rate','malformed'],default='normal');args=parser.parse_args()
    base=Path(args.directory);base.mkdir(parents=True,exist_ok=True)
    if args.kind=='gateway':_,app,_,_=build_gateway(base,mode=args.mode,wall_clock=True)
    else:
        service,app,_,owner=asyncio.run(build_franco(base/'franco.db',args.gateway_endpoint,wall_clock=True,transport=LoseAdmissionAck(base/'lost-admission.json') if args.lose_admission_ack else None))
        if args.kind=='control':app=service.research_control_application(TokenAuthenticator({OWNER_TOKEN:owner}))
    import uvicorn
    uvicorn.run(app,host='127.0.0.1',port=args.port,access_log=False,log_level='warning')

if __name__=='__main__':main()
