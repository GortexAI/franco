from dataclasses import replace
import pytest
from gortex_axi.messaging.events import AsyncInbox
from gortex_axi.tasks import TaskError
from franco.coordination.repository import CoordinationRepository
from tests.coordination_helpers import setup

@pytest.mark.asyncio
async def test_commit_crash_replay_ack_and_account_filters(tmp_path):
    s,policy,clock,(a,b,op,ex),events=await setup(tmp_path/'owner.db')
    async with s.transaction() as db:
        await db.execute("UPDATE companies SET name='Synthetic committed' WHERE id='account-a'")
        await events.append(db,'account-a','account.reserved',{'state':'held'},event_id='event-a')
        await events.append(db,'account-b','account.reserved',{'state':'held'},event_id='event-b')
    # Publication occurs after commit/restart by pulling the durable stream.
    page=await events.read(a,'gtm.warm_path',limit=1);assert [e['event_id'] for e in page['events']]==['event-a']
    inbox=AsyncInbox('owner',{'franco'})
    async def apply(db,event):await CoordinationRepository(db,'owner').put('fixture.consumer',event['event_id'],{'handled':True})
    async with s.transaction() as db:assert (await inbox.receive(db,page['events'][0],'franco',apply))['applied']
    # Consumer commits, then loses acknowledgment; replay does not mutate twice.
    again=await events.read(a,'gtm.warm_path',limit=1)
    async with s.transaction() as db:assert (await inbox.receive(db,again['events'][0],'franco',apply))['replayed']
    ack=await events.acknowledge(a,page['next_cursor']);assert ack==await events.acknowledge(a,page['next_cursor'])
    assert (await events.read(a,'gtm.warm_path',cursor=page['next_cursor']))['events']==[]
    assert (await events.read(a,'gtm.warm_path',company_ids=[]))['events']==[]
    with pytest.raises(PermissionError):await events.read(a,'gtm.warm_path',company_ids=['account-b'])
    with pytest.raises(PermissionError):await events.acknowledge(b,page['next_cursor'])
    policy.revoke(a.grant_id)
    with pytest.raises(PermissionError):await events.read(a,'gtm.warm_path',cursor=page['next_cursor'])

@pytest.mark.asyncio
async def test_retention_gap_and_private_payload_rollback(tmp_path):
    s,policy,clock,(a,b,op,ex),events=await setup(tmp_path/'owner.db')
    with pytest.raises(ValueError):
        async with s.transaction() as db:
            await db.execute("UPDATE companies SET name='must rollback' WHERE id='account-a'")
            await events.append(db,'account-a','reply.observed',{'body':'forbidden private body'})
    assert (await s.get_company('account-a')).name=='Synthetic A'
    async with s.transaction() as db:await db.execute('UPDATE franco_event_retention SET first_sequence=2')
    with pytest.raises(TaskError,match='event_cursor_expired'):await events.read(a,'gtm.warm_path')
