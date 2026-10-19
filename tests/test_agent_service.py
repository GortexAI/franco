import httpx
import pytest
from gortex_axi.auth import TokenAuthenticator
from gortex_axi.http.client import NativeClient
from gortex_axi.contracts.schema import DATA
from gortex_axi.contracts import TaskRequest
from gortex_axi.tasks import TaskError
import json
from franco.agent_service import FrancoService
from tests.coordination_helpers import setup,BUDGET

async def call(client,capability,input,key='read'):
    body={'version':'axi.task.v1','capability':capability,'input':input,'purpose':'gtm.warm_path','budget':BUDGET,'deadline_at':'2099-01-01T00:00:00Z','request_id':key,'idempotency_key':key}
    snapshot=await client.submit_task(body)
    import asyncio
    for _ in range(100):
        snapshot=await client.get_task(snapshot['task_id'])
        if snapshot['state'] in {'completed','failed'}:return snapshot
        await asyncio.sleep(.02)
    raise AssertionError(snapshot)

@pytest.mark.asyncio
async def test_scoped_native_v2_read_and_current_revocation(tmp_path):
    s,policy,clock,(a,b,op,ex),events=await setup(tmp_path/'owner.db');service=FrancoService(s,policy,clock)
    await service.context.configure_fixture_coverage(op,'account-a')
    app=service.application(TokenAuthenticator({'a':a,'b':b}))
    async with app.router.lifespan_context(app):
        ca=NativeClient('http://127.0.0.1:8764','a',transport=httpx.ASGITransport(app=app));cb=NativeClient('http://127.0.0.1:8764','b',transport=httpx.ASGITransport(app=app))
        listing=await call(ca,'franco.list_targets.v1',{'limit':10},'list');assert [x['company_id'] for x in listing['result']['targets']]==['account-a']
        read=await call(ca,'franco.account_context.v2',{'company_id':'account-a','prospect_id':'prospect-a'});assert read['result']['context_status']=='clear' and not read['result']['send_authorized']
        with pytest.raises(TaskError):await cb.get_task(read['task_id'])
        with pytest.raises(TaskError):await call(cb,'franco.account_context.v2',{'company_id':'account-a'},'cross-account')
        unknown=await call(cb,'franco.account_context.v2',{'company_id':'account-b'},'unknown');assert unknown['result']['context_status']=='unknown'
        mismatch=await call(ca,'franco.account_context.v2',{'company_id':'account-a','prospect_id':'prospect-b'},'mismatch');assert mismatch['error']['code']=='target_account_mismatch'
        await s.update_prospect_email('prospect-a','changed@a.example.com','verified')
        stale=await call(ca,'franco.account_context.v2',{'company_id':'account-a','prospect_id':'prospect-a'},'stale');assert stale['error']['code']=='identity_stale'
        from dataclasses import replace
        from gortex_axi.auth import Scope
        original=policy.grants[a.grant_id]
        policy.grants[a.grant_id]=replace(original,scope=Scope())
        with pytest.raises(TaskError):await ca.get_task(listing['task_id'])
        policy.grants[a.grant_id]=original
        policy.revoke(a.grant_id)
        with pytest.raises(TaskError):await ca.get_task(read['task_id'])
