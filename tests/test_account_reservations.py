import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
import pytest
from gortex_axi.tasks import TaskError
from franco.agent_service import FrancoService
from franco.coordination.service import AccountControl
from tests.coordination_helpers import setup

async def configured(path):
    s,policy,clock,ps,events=await setup(path);control=AccountControl(s,policy,clock,events);await control.context.configure_fixture_coverage(ps[2],'account-a');return s,policy,clock,ps,events,control

async def reserve_value(control,p):
    context=await control.context.inspect(p,'account-a','prospect-a')
    return {'company_id':'account-a','prospect_id':'prospect-a','mission_id':'mission','expected_context_version':context['context_version'],'purpose':'gtm.warm_path','requested_ttl_seconds':60,'handoff_mode':'only_if_idle','release_policy':'wait_for_reply'}

@pytest.mark.asyncio
async def test_reservation_replay_renewal_fencing_and_independent_stop(tmp_path):
    s,policy,clock,(a,b,op,ex),events,c=await configured(tmp_path/'owner.db')
    claim=await c.claim_admission('account-a','prospect-a')
    v=await reserve_value(c,a);first=await c.reserve(a,v,'key');doc=first['reservation'];assert first['disposition']=='reserved'
    assert (await c.reserve(a,v,'key'))['reservation']['reservation_id']==doc['reservation_id']
    with pytest.raises(TaskError):await c.reserve(a,dict(v,mission_id='changed'),'key')
    with pytest.raises(TaskError):
        async with s.transaction() as db:await c.validate_admission(db,claim)
    before=await c.context.inspect(a,'account-a')
    renewed=await c.renew(a,{'reservation_id':doc['reservation_id'],'expected_epoch':doc['epoch'],'requested_ttl_seconds':120})
    after=await c.context.inspect(a,'account-a');assert before['context_version']==after['context_version'] and after['context_status']=='active'
    with pytest.raises(PermissionError):await c.renew(b,{'reservation_id':doc['reservation_id'],'expected_epoch':doc['epoch'],'requested_ttl_seconds':120})
    c.permit_verifier=lambda *args:True
    await c.pin(ex,doc['reservation_id'],'action','sha256:'+'a'*64)
    clock.instant+=timedelta(seconds=121)
    async with s.transaction() as db:await c.expire(db,'account-a')
    release={'reservation_id':doc['reservation_id'],'expected_epoch':doc['epoch'],'reason':'fixture','paused_cold_disposition':'keep_paused'}
    assert (await c.release(a,release))['status']=='blocked'
    await c.observe_execution(ex,'action',state='accepted',evidence_ref='fake-accepted')
    assert (await c.release(a,release))['status']=='blocked'
    await c.observe_reply(op,doc['reservation_id'])
    assert (await c.release(a,release))['status']=='released'
    assert (await c.context.inspect(a,'account-a'))['context_status']=='blocked'
    with pytest.raises(TaskError):await c.claim_admission('account-a','prospect-a',kind='dispatch')

@pytest.mark.asyncio
async def test_independent_connections_cold_warm_race_and_pause_permissions(tmp_path):
    s,policy,clock,(a,b,op,ex),events,c=await configured(tmp_path/'owner.db');v=await reserve_value(c,a)
    barrier=__import__('threading').Barrier(2)
    def race(warm):
        barrier.wait()
        async def go():
            try:
                if warm:return ('warm',(await c.reserve(a,v,'race'))['disposition'])
                await c.claim_admission('account-a','prospect-a',kind='dispatch');return ('cold','claimed')
            except TaskError:return ('warm' if warm else 'cold','denied')
        return asyncio.run(go())
    results=await asyncio.to_thread(lambda:list(ThreadPoolExecutor(2).map(race,[True,False])))
    assert sum(state in {'reserved','claimed'} for _,state in results)==1

@pytest.mark.asyncio
async def test_queued_handoff_expiry_and_unknown_cold_dispatch(tmp_path):
    s,policy,clock,(a,b,op,ex),events,c=await configured(tmp_path/'owner.db')
    item=await s.add_outbox_item(prospect_id='prospect-a',to_email='person@a.example.com',subject='synthetic',body='synthetic',send_at='2026-01-01',status='approved')
    v=await reserve_value(c,a);assert (await c.reserve(a,v,'idle'))['disposition']=='conflict'
    v['handoff_mode']='pause_queued_cold'
    with pytest.raises(PermissionError):await c.reserve(a,v,'no-pause-grant')
    g=policy.grants[a.grant_id];policy.grants[a.grant_id]=replace(g,capabilities=g.capabilities|{'franco.pause_queued_cold.v1'})
    doc=(await c.reserve(a,v,'pause'))['reservation'];assert (await s.get_outbox_item(item))['status']=='paused'
    clock.instant+=timedelta(seconds=61)
    async with s.transaction() as db:await c.expire(db,'account-a')
    assert (await s.get_outbox_item(item))['status']=='paused'

@pytest.mark.asyncio
async def test_v1_snapshot_respects_native_hold_without_claiming_authority(tmp_path):
    from adam.bridges.franco import read_account
    s,policy,clock,(a,b,op,ex),events,c=await configured(tmp_path/'owner.db')
    doc=(await c.reserve(a,await reserve_value(c,a),'key'))['reservation']
    snapshot=read_account(s.db_path,'account-a')
    assert snapshot['context_status']=='active' and snapshot['snapshot_only']
    assert not snapshot['hold_applied'] and not snapshot['send_authorized']
