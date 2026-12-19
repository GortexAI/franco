"""Wake on durable state/events and reconcile periodically; heartbeat retained."""
import asyncio


class WorkflowLanes:
    def __init__(self,warm,research=None):self.warm,self.research=warm,research
    def supports(self,name):return bool(self.research and self.research.supports(name))
    async def run(self,stop):
        jobs=[asyncio.create_task(self.warm.run(stop))]
        if self.research:jobs.append(asyncio.create_task(self.research.run(stop)))
        try:await asyncio.gather(*jobs)
        finally:
            for job in jobs:job.cancel()
            await asyncio.gather(*jobs,return_exceptions=True)
