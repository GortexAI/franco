"""Explicit configured native operations client. Never opens ambient owner DBs."""
import argparse,asyncio,importlib,json,os,sys
from httpx import TransportError
from datetime import datetime,timezone,timedelta
from gortex_axi.http.client import NativeClient
from gortex_axi.tasks.runtime import TaskError,stamp
from . import INSPECT,RECONCILE

async def run(args,client):
 if args.group=='agent':
  return await client.describe(args.value,args.purpose) if args.value else await client.catalog(args.purpose)
 if args.group=='tasks':return await client.get_task(args.value)
 if args.group=='dispatch':
  if args.operation=='inspect':return await client._request('GET','/domain/v1/operations/accounts/'+__import__('urllib.parse',fromlist=['quote']).quote(args.value,safe=''))
  name=RECONCILE;value={'action_id':args.value}
 else:
  name='franco.account_context.v2';value={'company_id':args.value}
 body=dict(version='axi.task.v1',request_id=args.key,idempotency_key=args.key,capability=name,purpose=args.purpose,input=value,deadline_at=stamp(datetime.now(timezone.utc)+timedelta(seconds=120)),budget=dict(max_child_calls=0,max_depth=0,max_external_actions=0,max_model_calls=0,max_input_tokens=0,max_output_tokens=0))
 task=await client.submit_task(body)
 for _ in range(200):
  current=await client.get_task(task['task_id'])
  if current['state'] in {'completed','failed','expired','cancelled'}:
   if current['state']!='completed':raise TaskError((current.get('error') or {}).get('code','operation_failed'))
   result=current['result'];return result.get('reservation') if args.group=='account' and args.operation=='reservations' else result
  await asyncio.sleep(.05)
 return dict(task_id=task['task_id'],state='pending',next_action='inspect_task')

def main(argv=None):
 parser=argparse.ArgumentParser(description='Scoped Franco operations')
 parser.add_argument('group',choices=['agent','account','tasks','dispatch']);parser.add_argument('operation');parser.add_argument('value',nargs='?')
 parser.add_argument('--endpoint',default='http://127.0.0.1:8764');parser.add_argument('--purpose',default='gtm.warm_path');parser.add_argument('--key',default=None);parser.add_argument('--json',action='store_true');parser.add_argument('--factory',help='Explicit trusted module:function returning (service,auth)');parser.add_argument('--port',type=int,default=8764)
 args=parser.parse_args(argv)
 choices={'agent':{'describe','serve'},'account':{'context','reservations'},'tasks':{'inspect'},'dispatch':{'inspect','reconcile'}}
 if args.operation not in choices[args.group]:parser.error('Unsupported operation')
 try:
  if args.group=='agent' and args.operation=='serve':
   if not args.factory:raise ValueError('Explicit trusted service factory required; no ambient credentials/configuration')
   if not 1024<=args.port<=65535:raise ValueError('Invalid loopback port')
   module,name=args.factory.split(':');factory=getattr(importlib.import_module(module),name);service,auth=factory()
   import uvicorn
   uvicorn.run(service.application(auth),host='127.0.0.1',port=args.port,log_level='warning',access_log=False);return
  token=os.environ.get('FRANCO_AXI_TOKEN')
  if not token:raise TaskError('authentication_required',status=401)
  if args.group!='agent' and not args.value:raise ValueError('Exact resource ID required')
  if args.key is None:args.key='ops-'+__import__('uuid').uuid4().hex
  value=asyncio.run(run(args,NativeClient(args.endpoint,token)))
  print(json.dumps(value,indent=None if args.json else 2))
 except (TaskError,PermissionError,ValueError,TransportError) as exc:
  code='dependency_unavailable' if isinstance(exc,TransportError) else exc.code if isinstance(exc,TaskError) else 'scope_denied' if isinstance(exc,PermissionError) else 'invalid_request'
  print(json.dumps({'error':{'code':code}}));raise SystemExit(3 if code in {'scope_denied','authentication_required'} else 4)
