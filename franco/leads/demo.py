"""Executable fake-only independent-process research conformance demo."""
import argparse,asyncio,json,os,socket,sqlite3,subprocess,sys,tempfile
from pathlib import Path
from datetime import datetime,timedelta,timezone
import httpx
from gortex_axi.tasks.runtime import stamp
from .client import ResearchClient
from .synthetic import TOKEN,OWNER_TOKEN,BUDGET,plan_input,ProviderJournal


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));return sock.getsockname()[1]

async def run(base):
    base=Path(base);base.mkdir(parents=True,exist_ok=True)
    gp,fp,cp=port(),port(),port();gateway=f'http://127.0.0.1:{gp}';franco=f'http://127.0.0.1:{fp}';control=f'http://127.0.0.1:{cp}'
    processes=[];handles=[]
    async def start(kind,p):
        log=(base/(kind+'.log')).open('a');handles.append(log)
        args=[sys.executable,'-m','franco.leads.synthetic',kind,'--directory',str(base/('gateway' if kind=='gateway' else 'franco')),'--port',str(p),'--gateway-endpoint',gateway]
        if kind=='franco':args.append('--lose-admission-ack')
        child=subprocess.Popen(args,stdout=log,stderr=subprocess.STDOUT);processes.append(child)
        path='/research' if kind=='control' else '/axi/v1/manifest'
        async with httpx.AsyncClient(trust_env=False) as wire:
            for _ in range(200):
                if child.poll() is not None:raise RuntimeError((base/(kind+'.log')).read_text())
                try:
                    response=await wire.get(f'http://127.0.0.1:{p}'+path,timeout=.2)
                    if response.status_code==200:return child
                except httpx.TransportError:pass
                await asyncio.sleep(.025)
        raise RuntimeError('Synthetic service startup timeout')
    async def stop(child):
        child.terminate()
        try:await asyncio.to_thread(child.wait,timeout=10)
        except subprocess.TimeoutExpired:child.kill();await asyncio.to_thread(child.wait)
    client=ResearchClient(franco,TOKEN)
    deadline=stamp(datetime.now(timezone.utc)+timedelta(minutes=3))
    async def execute(name,value,key,actions=0):
        snap=await client.execute(name,value,key=key,deadline=deadline,budget=dict(BUDGET,max_external_actions=actions))
        snap=await client.wait(snap['task_id'],polls=200,interval=.1)
        if snap['state']!='completed':raise AssertionError(snap)
        return snap,client.result(snap)
    try:
        g=await start('gateway',gp);f=await start('franco',fp)
        manifest=await client.manifest();catalog=await client.catalog('research')
        descriptions={name:await client.describe(name,'research') for name in ['franco.plan_lead_list.v1','franco.build_lead_list.v1','franco.get_lead_list.v1','franco.promote_leads.v1']}
        planned,_=await execute('franco.plan_lead_list.v1',plan_input(),'demo-plan')
        # A funded gateway cannot override zero native external-action allowance.
        from gortex_axi.tasks import TaskError
        try:await client.execute('franco.build_lead_list.v1',{'list_id':'list-a','plan_revision':1},key='demo-zero',deadline=deadline,budget=dict(BUDGET,max_external_actions=0))
        except TaskError as error:assert error.code=='budget_exhausted'
        else:raise AssertionError('Zero native allowance admitted')
        body=client.request('franco.build_lead_list.v1',{'list_id':'list-a','plan_revision':1},key='demo-build',deadline=deadline,budget=BUDGET)
        submitted=await client.submit_task(body)
        marker=base/'franco/lost-admission.json'
        for _ in range(400):
            if marker.exists():break
            await asyncio.sleep(.01)
        assert marker.exists(),'Lost-ack injection was not reached'
        admitted=json.loads(marker.read_text())
        # Persist both services independently, then recover the exact native request.
        await stop(f);await stop(g)
        g=await start('gateway',gp);f=await start('franco',fp)
        recovered=await client.submit_task(body);assert recovered['task_id']==submitted['task_id']
        built=await client.wait(recovered['task_id'],polls=200,interval=.1)
        assert built['state']=='completed',built
        _,read=await execute('franco.get_lead_list.v1',{'list_id':'list-a','plan_revision':1},'demo-get')
        assert len(read['people'])==2 and len(read['opener'])==2
        assert {v['disposition'] for v in read['verification']}=={'verified','risky'}
        assert {v['disposition'] for v in read['company_fit']}=={'fit','rejected','unknown'}
        chosen=read['people'][0]
        promoted,promotion=await execute('franco.promote_leads.v1',{'list_id':'list-a','plan_revision':1,'selected':[{'candidate_id':chosen['candidate_id'],'revision':chosen['revision']}]},'demo-promote')
        assert promotion['promotions'][0]['admission']=='research_only'
        counts=ProviderJournal(base/'gateway/independent-provider.db').counts()
        assert counts=={'requests':5,'synthetic_usd_micros':50,'operations':{'news':1,'people':1,'search':1,'verify':2}},counts
        await start('control',cp)
        async with httpx.AsyncClient(trust_env=False,headers={'Authorization':'Bearer '+OWNER_TOKEN}) as wire:
            view=(await wire.get(control+'/control/research/v1/lists/list-a/1')).json()
        # Refresh through a new native read key after promotion history changed.
        _,read=await execute('franco.get_lead_list.v1',{'list_id':'list-a','plan_revision':1},'demo-get-after-promotion')
        assert view['research']==read
        assert view['gateway_cost_projections']==read['gateway_cost_projections']
        async def cli(arguments,token_name,token):
            invocation=[sys.executable,'-m','franco.leads.cli',*arguments]
            result=await asyncio.to_thread(subprocess.run,invocation,text=True,capture_output=True,timeout=30,env={**os.environ,token_name:token})
            if result.returncode:raise RuntimeError(result.stdout+result.stderr)
            return json.loads(result.stdout)
        cli_review=await cli(['--endpoint',control,'review','--list-id','list-a','--revision','1'],'FRANCO_RESEARCH_OPERATOR_TOKEN',OWNER_TOKEN)
        assert cli_review==view
        cli_task=await cli(['--endpoint',franco,'task','--task-id',built['task_id']],'FRANCO_RESEARCH_TOKEN',TOKEN)
        assert cli_task['task_id']==built['task_id'] and cli_task['state']=='completed'
        exported=await cli(['--endpoint',control,'export','--format','csv'],'FRANCO_RESEARCH_OPERATOR_TOKEN',OWNER_TOKEN)
        resource=await cli(['--endpoint',control,'resource','--resource-ref',exported['resource_ref']],'FRANCO_RESEARCH_OPERATOR_TOKEN',OWNER_TOKEN)
        assert resource['media_type']=='text/csv' and 'research_only' in resource['content']
        with sqlite3.connect(base/'franco/franco.db') as db:
            assert db.execute('SELECT COUNT(*) FROM outbox').fetchone()[0]==0
            assert db.execute('SELECT COUNT(*) FROM axi_actions').fetchone()[0]==0
            assert not db.execute("SELECT name FROM sqlite_master WHERE name='gateway_calls'").fetchall()
        with sqlite3.connect(base/'gateway/gateway.db') as db:
            calls=[{'action_id':row[0]} for row in db.execute('SELECT action_id FROM gateway_calls')]
        assert len(calls)==5
        return {'fixture_version':'franco.research.synthetic1','synthetic_only':True,'live_validation':'not_run','discovered_capabilities':list(descriptions),'plan_task':planned['task_id'],'build_task':built['task_id'],'promotion_task':promoted['task_id'],'lost_execute_request_id':admitted['request_id'],'lost_action_id':admitted['input']['action_id'],'gateway_action_ids':[c['action_id'] for c in calls],'both_services_restarted':True,'same_native_task_recovered':True,'owner_database_count':2,'zero_native_allowance_denied':True,'independent_provider_journal':counts,'owner_agent_projection_consistency':True,'independent_cli_commands':['task','review','export','resource'],'company_fit':{'fit':1,'rejected':1,'unknown':1,'denominator':3},'verification':{'verified':1,'risky':1,'denominator':2},'grounded_openers':{'count':2,'denominator':2},'raw_serp_news':'ambiguous stale snippet; insufficient','retained_news':'separately owner-observed identity-bound article','promotion_admission':'research_only','messaging_effects':0,'model_spend':'unavailable'}
    finally:
        for child in reversed(processes):
            if child.poll() is None:await stop(child)
        for log in handles:log.close()

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output');args=parser.parse_args()
    # Child services inherit only runtime locations, never real provider credentials.
    allowed={'PATH','PYTHONPATH','SYSTEMROOT','TMPDIR','LANG','LC_ALL'}
    for key in list(os.environ):
        if key not in allowed:os.environ.pop(key,None)
    with tempfile.TemporaryDirectory(prefix='franco-research-demo-') as directory:result=asyncio.run(run(directory))
    value=json.dumps(result,indent=2)+'\n'
    if args.output:Path(args.output).write_text(value)
    print(value,end='')

if __name__=='__main__':main()
