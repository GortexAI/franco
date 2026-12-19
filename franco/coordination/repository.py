"""Transaction-aware domain records use the shared AXI owner repository."""
import json
from gortex_axi.db.asyncio import AsyncRepository

async def one(db,sql,args=()):
    async with db.execute(sql,args) as cursor:return await cursor.fetchone()

async def rows(db,sql,args=()):
    async with db.execute(sql,args) as cursor:return await cursor.fetchall()

class CoordinationRepository(AsyncRepository):
    async def load(self,namespace,key):
        await self._check()
        row=await one(self.db,'SELECT revision,payload FROM axi_records WHERE namespace=? AND record_id=?',(namespace,key))
        return (row[0],json.loads(row[1])) if row else None
