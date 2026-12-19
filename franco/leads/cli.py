"""Research CLI using native AXI and the separate owner control listener."""
import argparse,asyncio,json,os
from pathlib import Path
from urllib.parse import quote
from gortex_axi.contracts import parse_json
from gortex_axi.http.client import NativeClient
from .client import ResearchClient

async def run(args,client):
    if args.command in {'review','decide','export','resource'}:
        if args.command=='resource':return await client._request('GET','/control/research/v1/resources/'+quote(args.resource_ref,safe=''),params={'envelope':'true'})
        base='/control/research/v1/lists/'+quote(args.list_id,safe='')+'/'+str(args.revision)
        if args.command=='review':return await client._request('GET',base)
        if args.command=='decide':return await client._request('POST',base+'/decision',{'expected_digest':args.digest,'decision':args.decision})
        return await client._request('POST',base+'/exports',{'format':args.format,'fields':args.fields.split(',')})
    if args.command=='task':return await client.get_task(args.task_id)
    if args.command=='cancel':return await client.cancel(args.task_id)
    if args.request:
        data=Path(args.request).read_bytes()
        if len(data)>65536:raise ValueError('Bounded request file required')
        value=parse_json(data)
    else:value={'list_id':args.list_id,'plan_revision':args.revision,'offset':args.offset,'limit':args.limit} if args.command=='get' else {'list_id':args.list_id,'plan_revision':args.revision}
    name={'plan':'franco.plan_lead_list.v1','build':'franco.build_lead_list.v1','get':'franco.get_lead_list.v1','promote':'franco.promote_leads.v1'}[args.command]
    budget={'max_child_calls':20,'max_depth':3,'max_external_actions':args.max_actions,'max_model_calls':0,'max_input_tokens':0,'max_output_tokens':0}
    snapshot=await client.execute(name,value,key=args.key,deadline=args.deadline,budget=budget)
    return await client.wait(snapshot['task_id']) if args.wait else snapshot

def main(argv=None):
    parser=argparse.ArgumentParser(description='Scoped native lead research')
    parser.add_argument('--endpoint',default='http://127.0.0.1:8764')
    sub=parser.add_subparsers(dest='command',required=True)
    for name in ['plan','build','get','promote','task','cancel','review','decide','export','resource']:
        cmd=sub.add_parser(name)
        if name=='resource':cmd.add_argument('--resource-ref',required=True);continue
        if name in {'task','cancel'}:cmd.add_argument('--task-id',required=True);continue
        cmd.add_argument('--list-id',default='list-a');cmd.add_argument('--revision',type=int,default=1)
        if name=='review':continue
        if name=='decide':
            cmd.add_argument('--digest',required=True);cmd.add_argument('--decision',choices=['approve','reject'],required=True);continue
        if name=='export':
            cmd.add_argument('--format',choices=['csv','json'],default='json');cmd.add_argument('--fields',default='candidate_id,email,title,admission');continue
        cmd.add_argument('--request',required=name in {'plan','promote'});cmd.add_argument('--key',required=True);cmd.add_argument('--deadline',required=True)
        cmd.add_argument('--max-actions',type=int,default=0);cmd.add_argument('--wait',action='store_true');cmd.add_argument('--offset',type=int,default=0);cmd.add_argument('--limit',type=int,default=100)
    args=parser.parse_args(argv)
    owner=args.command in {'review','decide','export','resource'}
    token=os.environ.get('FRANCO_RESEARCH_OPERATOR_TOKEN' if owner else 'FRANCO_RESEARCH_TOKEN')
    if not token:parser.error('Set the explicitly configured research token for this listener')
    client=NativeClient(args.endpoint,token) if owner else ResearchClient(args.endpoint,token)
    print(json.dumps(asyncio.run(run(args,client)),indent=2))

if __name__=='__main__':main()
