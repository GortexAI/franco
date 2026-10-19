import json
from dataclasses import replace
from datetime import timedelta
import pytest
import pytest_asyncio
from adam.introductions.synthetic import configured, prepare
from adam.introductions.validate import decide
from gortex_axi.auth import Grant, Principal, Scope
from gortex_axi.tasks import TaskError
from gortex_axi.tasks.runtime import stamp
from franco.coordination.approval_source import SharedActionSource
from franco.coordination.permits import Permits, AUTHORIZE, RECEIPT
from franco.coordination.receipts import record


@pytest_asyncio.fixture
async def fixture(tmp_path):
    a,p,op,value,f,app,holder,owner=await configured(tmp_path)
    async with app.router.lifespan_context(app):
        doc=(await prepare(a,p,value))['proposal']
        approval=await decide(a.introductions,op,doc['proposal_id'],dict(expected_revision=1,action_digest=doc['action_digest'],decision='approve'))
        budget=dict(max_child_calls=10,max_depth=3,max_external_actions=1,max_model_calls=0,max_input_tokens=0,max_output_tokens=0)
        g=Grant('executor','owner','executor',{'adam.execute_intro.v1',AUTHORIZE,RECEIPT},{'gtm.warm_path'},{'read','local_write','external_action'},Scope(accounts={'account-a','sender'},sources={'one'}),a.clock.now()+timedelta(days=1),budget,caller_classes={'executor'})
        executor=Principal('owner','executor','executor',1,'executor')
        a.policy.grants[g.grant_id]=g;f.policy.grants[g.grant_id]=g
        # The authoritative owner executor durably prepares its operation first.
        with a.runtime.transaction() as con:
            row=a.introductions.shared._current(con,doc['proposal_id'])
            con.execute('INSERT INTO axi_actions VALUES (?,?,?,?,?,?,?,?)',(doc['action_id'],doc['proposal_id'],1,row['task_id'],'executor',json.dumps({'account_id':'sender'}),'{}',doc['reservation_id']))
            con.execute("INSERT INTO axi_attempts VALUES (?,?,'prepared',1,NULL,NULL,NULL,?)",('attempt',doc['action_id'],row['task_id']))
        source=SharedActionSource(a.runtime,a.introductions.shared,executor,holder='adam')
        permits=Permits(f.coordination,source)
        ctx=await f.context.inspect(holder,'account-a','prospect-a')
        request=dict(reservation_id=doc['reservation_id'],expected_epoch=ctx['reservation']['epoch'],company_id='account-a',prospect_id='prospect-a',action_id=doc['action_id'],proposal_id=doc['proposal_id'],proposal_revision=1,action_digest=doc['action_digest'],approval_ref=approval['approval_id'],connector_account_id='sender',executor_id='executor',expected_context_version=ctx['context_version'])
        yield a,f,permits,executor,holder,owner,request



@pytest.mark.asyncio
async def test_own_reserve_renew_exact_review_pin_and_lost_response_replay(fixture):
    a,f,c,p,holder,owner,v=fixture
    await f.coordination.renew(holder,dict(reservation_id=v['reservation_id'],expected_epoch=v['expected_epoch'],requested_ttl_seconds=180))
    first=await c.authorize(p,v,'gtm.warm_path')
    assert first['reservation']['state']=='pinned' and first['permit']['reservation_epoch']==first['reservation']['epoch']
    replay=await c.authorize(p,dict(v,expected_epoch=999,expected_context_version='stale pre-pin response'),'gtm.warm_path')
    assert replay['permit']==first['permit']
    with pytest.raises(TaskError):await f.coordination.claim_admission('account-a','prospect-a',kind='dispatch')
    from franco.coordination.repository import one
    async with f.state.transaction() as db:assert (await one(db,"SELECT COUNT(*) FROM franco_domain_events WHERE event_type='reservation.pinned'"))[0]==1


@pytest.mark.asyncio
@pytest.mark.parametrize('change',['target','digest','account','ordinary_peer','revoked_approval','source_revoked','generation_revoked','identity','suppression','recipient_suppression','research_enrollment','new_attempt'])
async def test_substitution_current_authority_and_competition_block(fixture,change):
    a,f,c,p,holder,owner,v=fixture
    if change=='target':v['prospect_id']='different'
    if change=='digest':v['action_digest']='sha256:'+'0'*64
    if change=='account':v['connector_account_id']='different'
    if change=='ordinary_peer':p=holder
    if change=='revoked_approval':a.introductions.shared.revoke(v['approval_ref'],a.policy and Principal('owner','operator','a-operator',1,'owner','control'))
    if change=='source_revoked':a.introductions.service.domain.evidence.revoke('one')
    if change=='generation_revoked':a.policy.revoke('executor')
    if change=='identity':
        async with f.state.transaction() as db:await db.execute("UPDATE prospects SET email='moved@example.com' WHERE id='prospect-a'")
    if change=='suppression':await f.state.add_suppression('target@a.example.com',reason='synthetic')
    if change=='recipient_suppression':await f.state.add_suppression('middle@example.com',reason='synthetic recipient opt-out')
    if change=='research_enrollment':
        async with f.state.transaction() as db:await db.execute("UPDATE prospects SET campaign_admission='research_only' WHERE id='prospect-a'")
    if change=='new_attempt':
        await c.authorize(p,v,'gtm.warm_path')
        with a.runtime.transaction() as con:con.execute("UPDATE axi_attempts SET attempt_id='different'")
    with pytest.raises((TaskError,PermissionError)):await c.authorize(p,v,'gtm.warm_path')


@pytest.mark.asyncio
async def test_receipt_verified_monotonic_and_duplicate_does_not_release(fixture):
    a,f,c,p,holder,owner,v=fixture;issued=await c.authorize(p,v,'gtm.warm_path')
    receipt=dict(action_id=v['action_id'],attempt_id='attempt',permit_id=issued['permit']['permit_id'],receipt_revision=3,state='accepted',provider_evidence_ref='fake:submission-ack',observed_at=stamp(a.clock.now()))
    with pytest.raises(TaskError):await record(c,p,receipt,'gtm.warm_path')
    with a.runtime.transaction() as con:
        con.execute("UPDATE axi_attempts SET state='accepted',revision=3,receipt=?",(json.dumps({k:receipt[k] for k in ['state','receipt_revision','provider_evidence_ref','observed_at']}),))
    assert (await record(c,p,receipt,'gtm.warm_path'))['status']=='recorded'
    assert (await record(c,p,receipt,'gtm.warm_path'))['status']=='replayed'
    with pytest.raises(PermissionError):await record(c,holder,receipt,'gtm.warm_path')
    doc=issued['reservation'];release=dict(reservation_id=doc['reservation_id'],expected_epoch=doc['epoch'],reason='synthetic owner request',paused_cold_disposition='keep_paused')
    # manual_release still requires a holder/owner explicit request; receipt never releases.
    ctx=await f.context.inspect(holder,'account-a');assert ctx['reservation']['state']=='pinned'
    assert (await f.coordination.release(owner,release))['status']=='released'


@pytest.mark.asyncio
async def test_partition_after_permit_never_expires_or_cold_dispatches(fixture):
    a,f,c,p,holder,owner,v=fixture;issued=await c.authorize(p,v,'gtm.warm_path')
    a.clock.instant+=timedelta(days=3)
    async with f.state.transaction() as db:await f.coordination.expire(db,'account-a')
    from franco.coordination.repository import one
    async with f.state.transaction() as db:
        assert (await one(db,'SELECT state FROM account_reservations'))[0]=='pinned'
    with pytest.raises(TaskError):await f.coordination.claim_admission('account-a','prospect-a',kind='dispatch')


@pytest.mark.asyncio
async def test_authenticated_native_endpoint_installs_only_when_trusted_source_configured(fixture):
    import asyncio,httpx
    from gortex_axi.auth import TokenAuthenticator
    from gortex_axi.http.client import NativeClient
    a,f,c,p,holder,owner,v=fixture
    assert AUTHORIZE not in f.registry._entries
    f.permits=c
    f.register(AUTHORIZE);f.register(RECEIPT)
    app=f.application(TokenAuthenticator({'public-fake-executor':p,'public-fake-ordinary':holder}))
    client=NativeClient('http://127.0.0.1:8762','public-fake-executor',transport=httpx.ASGITransport(app=app))
    request=dict(version='axi.task.v1',request_id='permit',idempotency_key='permit',capability=AUTHORIZE,purpose='gtm.warm_path',input=v,deadline_at=stamp(a.clock.now()+timedelta(minutes=2)),budget=dict(max_child_calls=0,max_depth=0,max_external_actions=0,max_model_calls=0,max_input_tokens=0,max_output_tokens=0))
    task=await client.submit_task(request)
    for _ in range(200):
        task=await client.get_task(task['task_id'])
        if task['state'] in {'completed','failed'}:break
        await asyncio.sleep(.01)
    assert task['state']=='completed',task
    assert task['result']['permit']['action_id']==v['action_id']
    denied=NativeClient(client.config.endpoint,'public-fake-ordinary',transport=client.transport)
    with pytest.raises(TaskError) as error:await denied.submit_task(dict(request,request_id='denied',idempotency_key='denied'))
    assert error.value.status==403
