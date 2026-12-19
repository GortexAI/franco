import asyncio,json,re
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
import httpx,pytest,pytest_asyncio
from gortex_axi.auth import TokenAuthenticator
from gortex_axi.http.client import NativeClient
from gortex_axi.tasks.runtime import stamp,TaskError
from adam.introductions.execution_synthetic import configured
from adam.introductions.synthetic import prepare
from adam.introductions.validate import decide
from adam.web import control_application
from franco.operations import INSPECT,RECONCILE
from franco.operations.browser import review_application
from franco.operations.cli import run

@pytest_asyncio.fixture
async def fixture(tmp_path):
 a,p,op,v,f,old,holder,owner,lane,controls,connection,executor=await configured(tmp_path)
 for actor in [holder,owner,executor]:
  g=f.policy.grants[actor.grant_id];f.policy.grants[g.grant_id]=replace(g,capabilities=g.capabilities|{INSPECT,RECONCILE})
 ops=f.configure_operations(reconciler=lane.reconcile)
 app=f.application(TokenAuthenticator({'fake-peer':holder,'fake-owner':owner,'fake-executor':executor}))
 async with app.router.lifespan_context(app):yield a,p,op,v,f,owner,lane,controls,ops,app

@pytest.mark.asyncio
async def test_unfamiliar_agent_describes_inspects_blocked_account_and_cli_agrees(fixture,monkeypatch,capsys):
 a,p,op,v,f,owner,lane,controls,ops,app=fixture
 client=NativeClient('http://127.0.0.1:8762','fake-peer',transport=httpx.ASGITransport(app=app))
 description=await client.describe(INSPECT,'gtm.warm_path');assert description['capability']['effect']=='read'
 await f.state.add_suppression('target@a.example.com',reason='synthetic independent suppression')
 args=SimpleNamespace(group='dispatch',operation='inspect',value='account-a',purpose='gtm.warm_path')
 view=await run(args,client);assert view['context']['context_status']=='blocked';assert view['next_action']=='refresh_context'
 req=description['examples']['request'];req.update(request_id='inspect',idempotency_key='inspect',input={'company_id':'account-a'},deadline_at=stamp(a.clock.now()+timedelta(minutes=1)))
 task=await client.submit_task(req)
 for _ in range(100):
  result=await client.get_task(task['task_id'])
  if result['state']=='completed':break
  await asyncio.sleep(.01)
 assert result['state']=='completed',result
 assert result['result']==view
 with pytest.raises((TaskError,PermissionError)):await client._request('GET','/domain/v1/operations/accounts/other-account')
 assert not any(n in description['capability']['name'] for n in ['settings','suppression'])
 from franco.operations import cli
 class Unavailable:
  async def catalog(self,purpose):raise httpx.ReadTimeout('Synthetic loopback unavailable')
 monkeypatch.setenv('FRANCO_AXI_TOKEN','public-fake-cli')
 monkeypatch.setattr(cli,'NativeClient',lambda *a,**k:Unavailable())
 with pytest.raises(SystemExit) as failure:await asyncio.to_thread(cli.main,['agent','describe','--json'])
 assert failure.value.code==4
 assert json.loads(capsys.readouterr().out)=={'error':{'code':'dependency_unavailable'}}


@pytest.mark.asyncio
async def test_unknown_is_inspectable_after_expiry_and_source_revocation_without_resend(fixture):
 a,p,op,v,f,owner,lane,controls,ops,app=fixture
 doc=(await prepare(a,p,v))['proposal'];await decide(a.introductions,op,doc['proposal_id'],dict(expected_revision=1,action_digest=doc['action_digest'],decision='approve'))
 from adam.introductions.execution import EXECUTE
 req=dict(version='axi.task.v1',request_id='execute',idempotency_key='execute',capability=EXECUTE,purpose='gtm.warm_path',input=dict(proposal_id=doc['proposal_id'],action_id=doc['action_id'],proposal_revision=1),deadline_at=stamp(a.clock.now()+timedelta(minutes=2)),budget=dict(max_child_calls=4,max_depth=1,max_external_actions=1,max_model_calls=0,max_input_tokens=0,max_output_tokens=0))
 task=a.runtime.submit_task(req,p);controls['lose_response']=True;await lane.execute(task['task_id']);a.clock.instant+=timedelta(minutes=10);a.domain.evidence.revoke('one')
 view=await ops.inspect(owner,'account-a');assert view['context']['reservation']['state']=='recovery_required';assert view['actions'][0]['state']=='delivery_unknown';assert view['actions'][0]['acceptance_level']=='unknown';assert view['next_action']=='reconcile_existing_attempt'
 client=NativeClient('http://127.0.0.1:8762','fake-peer',transport=httpx.ASGITransport(app=app))
 with pytest.raises((TaskError,PermissionError)):await client.describe(RECONCILE,'gtm.warm_path')

@pytest.mark.asyncio
async def test_owner_browser_exact_review_and_peer_cannot_approve(fixture):
 a,p,op,v,f,owner,lane,controls,ops,app=fixture
 doc=(await prepare(a,p,v))['proposal'];origin='http://127.0.0.1:8971';password='public-synthetic-owner-password'
 web=review_application(ops,a,op,owner,password,origin)
 async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web),base_url=origin) as c:
  page=await c.get('/login');nonce=re.search('name="nonce" value="([^"]+)"',page.text)[1]
  assert (await c.post('/login',data={'nonce':nonce,'password':password},headers={'origin':origin})).status_code==303
  human=await c.get('/operations/accounts/account-a');assert human.status_code==200;assert 'Provider submission' in human.text and 'Business outcome' in human.text
  proposal=await c.get('/proposals/'+doc['proposal_id']);assert doc['action_digest'] in proposal.text;assert '/control/v1/proposals/' in proposal.text
  csrf=re.search('name="csrf" value="([^"]+)"',proposal.text)[1]
  bad=await c.post('/control/v1/proposals/'+doc['proposal_id']+'/decision',data={'csrf':csrf,'expected_revision':2,'action_digest':doc['action_digest'],'decision':'approve'},headers={'origin':origin});assert bad.status_code==409
  ok=await c.post('/control/v1/proposals/'+doc['proposal_id']+'/decision',data={'csrf':csrf,'expected_revision':1,'action_digest':doc['action_digest'],'decision':'approve'},headers={'origin':origin});assert ok.status_code==303
  assert (await c.post('/control/v1/proposals/'+doc['proposal_id']+'/decision',data={},headers={'origin':'http://evil.invalid'})).status_code==403
  assert (await c.get('/operations/accounts/account-a',headers={'host':'evil.invalid'})).status_code==403
 control=control_application(a,TokenAuthenticator({'peer':p}))
 async with httpx.AsyncClient(transport=httpx.ASGITransport(app=control),base_url=origin) as c:
  denial=await c.post('/control/v1/proposals/'+doc['proposal_id']+'/decision',json={'expected_revision':1,'action_digest':doc['action_digest'],'decision':'approve'},headers={'authorization':'Bearer peer'});assert denial.status_code==403
