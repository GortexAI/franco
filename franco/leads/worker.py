"""Dedicated research lane on AXI tasks/claims, separate from messaging."""
import asyncio,json
import httpx
from datetime import timedelta
from gortex_axi.auth import Principal
from gortex_axi.tasks.runtime import TaskError,TERMINAL,stamp

class LeadLane:
    def __init__(self,service):self.service=service;self.runtime=service.runtime
    def supports(self,capability):return capability=='franco.build_lead_list.v1'
    def claim(self):
        r=self.runtime;r.recover_expired_claims()
        with r.transaction() as tx:
            for task in tx.execute('SELECT * FROM axi_tasks ORDER BY rowid'):
                req=json.loads(task['request']);snap=json.loads(task['snapshot'])
                if not self.supports(req['capability']) or snap['state'] in TERMINAL:continue
                step=tx.execute('SELECT * FROM axi_steps WHERE task_id=?',(task['task_id'],)).fetchone()
                if step['state']=='running':continue
                try:p=r._original(task,tx)
                except PermissionError:
                    r._save(tx,task,'failed',error=TaskError('scope_denied',recovery='request_review').wire());continue
                generation=step['generation']+1
                tx.execute("UPDATE axi_steps SET state='running',generation=?,worker_id='franco-research',lease_until=? WHERE step_id=?",(generation,stamp(r.clock.now()+timedelta(seconds=30)),step['step_id']))
                r._save(tx,task,'running')
                return {'task_id':task['task_id'],'step_id':step['step_id'],'generation':generation,'worker_id':'franco-research'},p,req['input']
        return None
    async def run_once(self):
        claimed=await asyncio.to_thread(self.claim)
        if claimed is None:return False
        claim,p,value=claimed
        async def renew():
            while True:
                await asyncio.sleep(10);await asyncio.to_thread(self.runtime.renew_lease,claim,lease_seconds=30)
        timer=asyncio.create_task(renew())
        try:
            result=await self.service.workflow.run(p,value['list_id'],value['plan_revision'],claim['task_id'])
            if result['status']=='partial':await asyncio.to_thread(self.runtime.wait_step,claim,'reconciliation')
            else:await asyncio.to_thread(self.runtime.complete_step,claim,result)
        except asyncio.CancelledError:
            from gortex_axi.workers.claims import abandon
            await asyncio.to_thread(abandon,self.runtime,claim);raise
        except httpx.TransportError:
            try:await asyncio.to_thread(self.runtime.wait_step,claim,'reconciliation',error=TaskError('delivery_unresolved','Gateway admission/receipt is uncertain; recover the same request',recovery='reconcile').wire())
            except TaskError:pass
        except (PermissionError,TaskError) as error:
            try:await asyncio.to_thread(self.runtime.fail_step,claim,TaskError(error.code if isinstance(error,TaskError) else 'scope_denied',recovery='request_review').wire())
            except TaskError:pass
        except Exception:
            try:await asyncio.to_thread(self.runtime.fail_step,claim,TaskError('execution_failed','Research failed; retain child references and inspect recovery',recovery='request_review').wire())
            except TaskError:pass
        finally:
            timer.cancel();await asyncio.gather(timer,return_exceptions=True)
        return True
    async def run(self,stop):
        while not stop.is_set():
            await self.run_once()
            try:await asyncio.wait_for(stop.wait(),timeout=.1)
            except TimeoutError:pass
