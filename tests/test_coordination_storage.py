import asyncio
import sqlite3
from pathlib import Path
import pytest
import aiosqlite
from franco.state import StateManager,MIGRATIONS
from franco.migrations import migrate
from franco.coordination.repository import CoordinationRepository


@pytest.mark.asyncio
async def test_v12_upgrade_concurrent_initializers_and_atomic_owner_events(tmp_path):
    path=tmp_path/'synthetic.db'
    async with aiosqlite.connect(path) as db:
        await migrate(db,MIGRATIONS[:12])
        await db.execute("INSERT INTO companies(id,name,domain) VALUES ('company','Synthetic Co','example.com')")
        await db.execute("INSERT INTO prospects(id,company_id,email,status,score) VALUES ('prospect','company','person@example.com','queued',99)")
        await db.execute("INSERT INTO suppressions(value,reason) VALUES ('blocked@example.com','fixture')")
        await db.execute("INSERT INTO outbox(id,prospect_id,subject,body,status,message_id,provider) VALUES ('queued','prospect','synthetic subject','synthetic queued text','pending_review','fake-provider-id','smtp')")
        await db.commit()
    states=[StateManager(str(path),owner_id='owner') for _ in range(4)]
    await asyncio.gather(*(s.init_db() for s in states));state=states[0]
    async with state.transaction() as db:
        assert (await db.execute_fetchall('PRAGMA user_version'))[0][0]==len(MIGRATIONS)
        assert (await db.execute_fetchall('SELECT body,message_id,status FROM outbox'))[0][:]==('synthetic queued text','fake-provider-id','pending_review')
        assert len(await db.execute_fetchall('SELECT * FROM franco_migration_history'))==len(MIGRATIONS)
    with pytest.raises(RuntimeError):
        async with state.transaction() as db:
            await db.execute("UPDATE prospects SET score=1 WHERE id='prospect'")
            repo=CoordinationRepository(db,'owner');await repo.put('fixture','record',{'state':'changed'})
            raise RuntimeError('synthetic failure before event commit')
    assert (await state.get_prospect('prospect')).score==99
    async with state.transaction() as db:assert await CoordinationRepository(db,'owner').load('fixture','record') is None
    await state.init_db()


@pytest.mark.asyncio
async def test_migration_ddl_and_marker_rollback_newer_schema_and_cas(tmp_path):
    state=StateManager(str(tmp_path/'synthetic.db'),owner_id='owner');await state.init_db()
    async def fail(version,index):raise RuntimeError('synthetic migration interruption')
    async with state._connect() as db:
        with pytest.raises(RuntimeError):await migrate(db,MIGRATIONS+['CREATE TABLE should_rollback (id TEXT);'],after_statement=fail)
        assert (await db.execute_fetchall('PRAGMA user_version'))[0][0]==len(MIGRATIONS)
        assert not await db.execute_fetchall("SELECT name FROM sqlite_master WHERE name='should_rollback'")
    async with state.transaction() as db:await CoordinationRepository(db,'owner').put('fixture','record',{'state':'one'})
    with pytest.raises(ValueError):
        async with state.transaction() as db:await CoordinationRepository(db,'owner').put('fixture','record',{'state':'stale'},expected_revision=2)
    async with state._connect() as db:await db.execute('PRAGMA user_version=999');await db.commit()
    with pytest.raises(ValueError):await state.init_db()
