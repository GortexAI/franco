"""Franco-owned migration execution; imports do not open any database."""
import hashlib
import sqlite3
from datetime import datetime,timezone


def statements(script):
    buffer=''
    for char in script:
        buffer+=char
        if char==';' and sqlite3.complete_statement(buffer):
            yield buffer;buffer=''
    if buffer.strip() and not all(not line.strip() or line.lstrip().startswith('--') for line in buffer.splitlines()):
        raise ValueError('Incomplete migration SQL')


async def migrate(db,scripts,*,after_statement=None):
    # One write lock includes version inspection: concurrent initializers never
    # both act on the same stale PRAGMA value. No executescript implicit commit.
    await db.execute('BEGIN IMMEDIATE')
    try:
        async with db.execute('PRAGMA user_version') as cursor:(version,)=await cursor.fetchone()
        if version>len(scripts):raise ValueError('Newer Franco schema; upgrade binary')
        await db.execute('CREATE TABLE IF NOT EXISTS franco_migration_history(version INTEGER PRIMARY KEY,checksum TEXT NOT NULL,applied_at TEXT NOT NULL)')
        async with db.execute('SELECT version,checksum FROM franco_migration_history') as cursor:history=dict(await cursor.fetchall())
        if set(history)-set(range(1,len(scripts)+1)):raise ValueError('Unknown migration history')
        for target,script in enumerate(scripts,start=1):
            checksum=hashlib.sha256(script.encode()).hexdigest()
            if target in history and history[target]!=checksum:raise ValueError('Franco migration checksum conflict')
            if version<target:
                for index,statement in enumerate(statements(script)):
                    await db.execute(statement)
                    if after_statement:await after_statement(target,index)
                await db.execute('PRAGMA user_version='+str(target))
            if target not in history:await db.execute('INSERT INTO franco_migration_history VALUES (?,?,?)',(target,checksum,datetime.now(timezone.utc).isoformat()))
        await db.commit()
    except BaseException:
        await db.rollback();raise
