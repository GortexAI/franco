import importlib
import aiosqlite
import pytest
from franco.state import StateManager,MIGRATIONS
from franco.migrations import migrate
from franco.coordination.repository import CoordinationRepository

@pytest.mark.asyncio
async def test_research_upgrade_preserves_native_projections_and_legacy_rows(tmp_path,monkeypatch):
    path=tmp_path/'owner.db'
    async with aiosqlite.connect(path) as db:
        await migrate(db,MIGRATIONS[:17])
        await db.execute("INSERT INTO companies(id,name,domain) VALUES ('company','Synthetic Co','example.com')")
        await db.execute("INSERT INTO prospects(id,company_id,email,status,score) VALUES ('prospect','company','synthetic@example.com','new',99)")
        await db.execute("INSERT INTO suppressions(value,reason) VALUES ('blocked@example.com','fixture')")
        await db.execute("INSERT INTO outbox(id,prospect_id,status,body) VALUES ('queued','prospect','pending_review','synthetic')")
        await db.commit()
    state=StateManager(str(path));await state.enable_coordination('owner')
    async with state.transaction() as db:
        await CoordinationRepository(db,'owner').put('legacy.reference','approval-attempt',{'approval_ref':'synthetic-approval','attempt_ref':'synthetic-attempt','certainty':'unknown'})
        before={table:[tuple(x) for x in await db.execute_fetchall('SELECT * FROM '+table)] for table in ['prospects','suppressions','outbox','axi_records']}
    # Module import cannot choose a path or migrate a database.
    monkeypatch.setattr(StateManager,'init_db',lambda *_:(_ for _ in ()).throw(AssertionError('import opened DB')))
    import franco.leads.repository
    importlib.reload(franco.leads.repository)
    monkeypatch.undo()
    await state.init_db();await state.init_db()
    async with state.transaction() as db:
        for table,expected in before.items():
            actual=[tuple(x) for x in await db.execute_fetchall('SELECT * FROM '+table)]
            assert [row[:len(expected[index])] for index,row in enumerate(actual)]==expected
        assert (await db.execute_fetchall("SELECT causation_ref FROM outbox WHERE id='queued'"))[0][0]==''
        assert len(await db.execute_fetchall('SELECT * FROM franco_migration_history'))==len(MIGRATIONS)
        assert not await db.execute_fetchall('SELECT * FROM research_plans')
