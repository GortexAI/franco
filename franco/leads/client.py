"""Typed client over the four published native AXI research capabilities."""
import asyncio
from gortex_axi.http.client import NativeClient
from gortex_axi.contracts import TaskResponse,TaskRequest
from .contracts import CONTRACTS,install_contracts

class ResearchClient(NativeClient):
    def __init__(self,*args,**kwargs):install_contracts();super().__init__(*args,**kwargs)
    def request(self,name,value,*,key,deadline,budget,purpose='research'):
        model=CONTRACTS[name][0]
        return TaskRequest.model_validate({'version':'axi.task.v1','request_id':key,'idempotency_key':key,'capability':name,'purpose':purpose,'input':model.model_validate(value).wire(),'deadline_at':deadline,'budget':budget}).wire()
    async def execute(self,name,value,**options):
        return await self.submit_task(self.request(name,value,**options))
    async def wait(self,task_id,*,polls=200,interval=.05):
        if type(polls) is not int or not 1<=polls<=200 or not .01<=interval<=1:raise ValueError('Bounded polling required')
        for _ in range(polls):
            current=await self.get_task(task_id)
            if current['state'] in {'completed','failed','cancelled','expired'}:return current
            await asyncio.sleep(interval)
        return current
    def result(self,snapshot):
        if snapshot['state']!='completed':raise ValueError('Result not completed; inspect waiting state')
        return CONTRACTS[snapshot['capability']][1].model_validate(snapshot['result']).wire()
