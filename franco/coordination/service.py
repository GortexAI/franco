"""Short async account transactions; no provider/model work inside the lock."""
from datetime import timedelta
import json
from uuid import uuid4
from gortex_axi.contracts import input_model
from gortex_axi.contracts.canonical import action_digest
from gortex_axi.tasks.runtime import TaskError,stamp,instant
from .context import AccountContext
from .repository import one,rows,CoordinationRepository

class AccountControl:
    def __init__(self,state,policy,clock,events,*,permit_verifier=None):
        self.state=state;self.policy=policy;self.clock=clock;self.events=events;self.context=AccountContext(state,policy,clock);self.permit_verifier=permit_verifier
    def _auth(self,p,cap,purpose,company):return self.context.authorize(p,cap,purpose,[company],effect='local_write')
    async def _reservation(self,db,reservation_id):
        row=await one(db,'SELECT * FROM account_reservations WHERE reservation_id=?',(reservation_id,))
        if not row:raise TaskError('inaccessible_object',status=404)
        return row,json.loads(row['document'])
    def _holder(self,p,row):
        grant=self.policy.active_grant(p)
        if p.owner_id!=self.state.owner_id or row['holder']!=p.caller_id and not (p.caller_class=='owner' and p.plane=='control'):raise PermissionError('Reservation holder required')
    async def _save(self,db,row,doc,**fields):
        await db.execute('UPDATE account_reservations SET state=?,epoch=?,document=? WHERE reservation_id=?',(doc['state'],doc['epoch'],json.dumps(doc,sort_keys=True),row['reservation_id']))
        for key,value in fields.items():
            if key not in {'possible_effect','settled','reply_observed'}:raise ValueError('Unknown transition field')
            await db.execute('UPDATE account_reservations SET '+key+'=? WHERE reservation_id=?',(value,row['reservation_id']))
    async def expire(self,db,company_id):
        row=await one(db,"SELECT * FROM account_reservations WHERE company_id=? AND state IN ('held','pinned','recovery_required')",(company_id,))
        if not row:return
        doc=json.loads(row['document'])
        if doc['expires_at'] and instant(doc['expires_at'])<=self.clock.now():
            if row['possible_effect']:
                if doc['state']!='recovery_required':
                    doc['state']='recovery_required';doc['reasons']=['delivery_unresolved'];await self._save(db,row,doc)
                    await self.events.append(db,company_id,'reservation.recovery_required',{'reservation_id':doc['reservation_id'],'state':doc['state']})
            else:
                doc['state']='expired';await self._save(db,row,doc)
                await db.execute('UPDATE account_controls SET reservation_id=NULL,epoch=epoch+1,context_revision=context_revision+1 WHERE company_id=?',(company_id,))
                await self.events.append(db,company_id,'reservation.expired',{'reservation_id':doc['reservation_id'],'state':'expired'})
    async def reserve(self,p,v,key,*,purpose='gtm.warm_path'):
        v=input_model('franco.reserve_account.v1').model_validate(v).wire();company=v['company_id'];self._auth(p,'franco.reserve_account.v1',purpose,company)
        if v['purpose']!=purpose:raise PermissionError('Purpose mismatch')
        fingerprint=action_digest(v)
        async with self.state.transaction() as db:
            old=await one(db,'SELECT * FROM account_reservations WHERE holder=? AND idempotency_key=?',(p.caller_id,key))
            if old:
                if old['fingerprint']!=fingerprint:raise TaskError('idempotency_conflict')
                self._holder(p,old);doc=json.loads(old['document']);snap=await self.context.snapshot(db,company,v.get('prospect_id'))
                return self._reserved_result(snap,doc,'reserved' if doc['state'] in {'held','pinned'} else 'conflict')
            await self.expire(db,company);snap=await self.context.snapshot(db,company,v.get('prospect_id'))
            if snap['context_version']!=v['expected_context_version']:raise TaskError('context_changed',recovery='refresh_context')
            if 'delivery_unresolved' in snap['reasons']:return self._reserved_result(snap,None,'draining',['dispatch_in_progress'])
            dispatch=await one(db,"SELECT admission_id FROM account_admissions WHERE company_id=? AND kind='dispatch' AND state='claimed'",(company,))
            if dispatch:return self._reserved_result(snap,None,'draining',['dispatch_in_progress'])
            if snap['context_status']=='blocked':return self._reserved_result(snap,None,'conflict',['account_blocked'])
            if 'provider_coordination_unsupported' in snap['reasons']:raise TaskError('provider_coordination_unsupported',recovery='request_review')
            if snap['reservation']:return self._reserved_result(snap,None,'conflict',['reservation_conflict'])
            queued=await rows(db,"SELECT o.* FROM outbox o JOIN prospects p ON p.id=o.prospect_id WHERE p.company_id=? AND o.kind='sequence' AND o.status IN ('pending_review','approved')",(company,))
            if snap['context_status']=='active' and v['handoff_mode']!='pause_queued_cold':return self._reserved_result(snap,None,'conflict',['account_active'])
            if v['handoff_mode']=='pause_queued_cold':
                grant=self.policy.active_grant(p)
                if 'franco.pause_queued_cold.v1' not in grant.capabilities and not(p.caller_class=='owner' and p.plane=='control'):raise PermissionError('Explicit pause-queued-cold authority required')
                # Already contacted work cannot be retracted by pausing unsent rows.
                contacts=await rows(db,'SELECT status FROM prospects WHERE company_id=?',(company,))
                if any(x['status']=='contacted' for x in contacts):return self._reserved_result(snap,None,'conflict',['account_active'])
            rid='reservation_'+uuid4().hex
            await db.execute('UPDATE account_controls SET epoch=epoch+1,context_revision=context_revision+1,reservation_id=? WHERE company_id=?',(rid,company))
            control=await one(db,'SELECT epoch FROM account_controls WHERE company_id=?',(company,))
            expires=min(self.clock.now()+timedelta(seconds=v['requested_ttl_seconds']),self.policy.active_grant(p).expires_at)
            doc={'reservation_id':rid,'company_id':company,'prospect_id':v.get('prospect_id'),'mission_id':v['mission_id'],'state':'held','epoch':control[0],'held_at':stamp(self.clock.now()),'expires_at':stamp(expires),'release_policy':v['release_policy'],'blocking_action_ids':[],'reasons':[]}
            await db.execute('INSERT INTO account_reservations(reservation_id,company_id,holder,mission_id,purpose,state,epoch,document,idempotency_key,fingerprint) VALUES (?,?,?,?,?,?,?,?,?,?)',(rid,company,p.caller_id,v['mission_id'],purpose,'held',doc['epoch'],json.dumps(doc,sort_keys=True),key,fingerprint))
            for item in queued:
                await db.execute('UPDATE outbox SET status=\'paused\',revision=revision+1,error=? WHERE id=? AND revision=?',('warm_reservation',item['id'],item['revision']))
                await db.execute('INSERT INTO account_paused_cold VALUES (?,?,?,?)',(rid,item['id'],item['revision']+1,item['status']))
            await db.execute("UPDATE account_admissions SET state='fenced' WHERE company_id=? AND kind='draft' AND state='claimed'",(company,))
            await self.events.append(db,company,'reservation.held',{'reservation_id':rid,'state':'held','epoch':doc['epoch']})
            return self._reserved_result(await self.context.snapshot(db,company,v.get('prospect_id')),doc,'reserved')
    @staticmethod
    def _reserved_result(snap,reservation,disposition,reasons=()):
        return {'status':'evaluated','observed_at':snap['observed_at'],'disposition':disposition,'reservation':reservation,'reasons':list(reasons),'context_version':snap['context_version']}
    async def renew(self,p,v,*,purpose='gtm.warm_path'):
        v=input_model('franco.renew_reservation.v1').model_validate(v).wire()
        async with self.state.transaction() as db:
            row,doc=await self._reservation(db,v['reservation_id']);self._auth(p,'franco.renew_reservation.v1',purpose,row['company_id']);self._holder(p,row)
            await self.expire(db,row['company_id']);row,doc=await self._reservation(db,v['reservation_id'])
            if row['epoch']!=v['expected_epoch'] or doc['state']!='held':raise TaskError('reservation_fenced')
            doc['expires_at']=stamp(min(self.clock.now()+timedelta(seconds=v['requested_ttl_seconds']),self.policy.active_grant(p).expires_at));await self._save(db,row,doc)
            # Operational TTL renewal changes neither account epoch nor material context.
            await self.events.append(db,row['company_id'],'reservation.renewed',{'reservation_id':doc['reservation_id'],'state':doc['state']})
            return {'status':'retrieved','observed_at':stamp(self.clock.now()),'reservation':doc,'reasons':[]}
    async def release(self,p,v,*,purpose='gtm.warm_path'):
        v=input_model('franco.release_reservation.v1').model_validate(v).wire()
        async with self.state.transaction() as db:
            row,doc=await self._reservation(db,v['reservation_id']);self._auth(p,'franco.release_reservation.v1',purpose,row['company_id']);self._holder(p,row)
            if row['epoch']!=v['expected_epoch']:raise TaskError('reservation_fenced')
            if doc['state']=='released':return {'status':'already_released','observed_at':stamp(self.clock.now()),'reservation':doc,'reasons':[]}
            reasons=[]
            if row['possible_effect'] and not row['settled']:reasons.append('delivery_unresolved')
            if row['possible_effect'] and doc['release_policy']=='wait_for_reply' and not row['reply_observed']:reasons.append('waiting_for_reply')
            if row['possible_effect'] and doc['release_policy']=='cooldown_then_recheck':reasons.append('manual_recheck_required')
            if reasons:return {'status':'blocked','observed_at':stamp(self.clock.now()),'reservation':doc,'reasons':reasons}
            doc['state']='released';doc['reasons']=[v['reason'][:500]];await self._save(db,row,doc)
            await db.execute('UPDATE account_controls SET reservation_id=NULL,epoch=epoch+1,context_revision=context_revision+1 WHERE company_id=?',(row['company_id'],))
            if v['paused_cold_disposition']!='keep_paused':
                for item in await rows(db,'SELECT * FROM account_paused_cold WHERE reservation_id=?',(row['reservation_id'],)):
                    await db.execute("UPDATE outbox SET status=?,revision=revision+1 WHERE id=? AND revision=? AND status='paused'",('pending_review' if v['paused_cold_disposition']=='return_to_review' else 'cancelled',item['outbox_id'],item['revision']))
            await self.events.append(db,row['company_id'],'reservation.released',{'reservation_id':doc['reservation_id'],'state':'released','reason':v['reason'][:500]})
            return {'status':'released','observed_at':stamp(self.clock.now()),'reservation':doc,'reasons':[]}
    async def claim_admission(self,company_id,prospect_id,*,kind='draft',policy_digest='legacy',ttl_seconds=120):
        if kind not in {'draft','dispatch'}:raise ValueError('Invalid admission kind')
        async with self.state.transaction() as db:
            await self.expire(db,company_id);snap=await self.context.snapshot(db,company_id,prospect_id)
            if snap['context_status']=='blocked' or snap['reservation']:raise TaskError('account_blocked')
            # Only unstarted draft claims expire automatically. Dispatch claims
            # retain authority until explicit no-effect/receipt reconciliation.
            await db.execute("UPDATE account_admissions SET state='expired' WHERE company_id=? AND kind='draft' AND state='claimed' AND expires_at<=?",(company_id,stamp(self.clock.now())))
            if await one(db,"SELECT 1 FROM account_admissions WHERE company_id=? AND state='claimed'",(company_id,)):raise TaskError('account_active')
            prospect=await one(db,'SELECT * FROM prospects WHERE id=? AND company_id=?',(prospect_id,company_id))
            if not prospect:raise TaskError('target_account_mismatch')
            admission='admission_'+uuid4().hex
            document={'admission_id':admission,'company_id':company_id,'prospect_id':prospect_id,'epoch':(await one(db,'SELECT epoch FROM account_controls WHERE company_id=?',(company_id,)))[0],'context_version':snap['context_version'],'identity_digest':self.context.identity_digest(prospect),'policy_digest':policy_digest,'kind':kind}
            await db.execute('INSERT INTO account_admissions VALUES (?,?,?,?,?,?,?,?)',(admission,company_id,prospect_id,document['epoch'],kind,'claimed',stamp(self.clock.now()+timedelta(seconds=ttl_seconds)),json.dumps(document,sort_keys=True)))
            await self.events.append(db,company_id,'admission.claimed',{'admission_id':admission,'prospect_id':prospect_id,'state':'claimed'})
            return document
    async def validate_admission(self,db,admission,*,policy_digest='legacy'):
        row=await one(db,"SELECT * FROM account_admissions WHERE admission_id=? AND state='claimed'",(admission['admission_id'],))
        if not row or row['document']!=json.dumps(admission,sort_keys=True) or instant(row['expires_at'])<=self.clock.now():raise TaskError('admission_fenced')
        snap=await self.context.snapshot(db,row['company_id'],row['prospect_id'])
        epoch=(await one(db,'SELECT epoch FROM account_controls WHERE company_id=?',(row['company_id'],)))[0]
        if epoch!=admission['epoch'] or snap['context_version']!=admission['context_version'] or policy_digest!=admission['policy_digest']:raise TaskError('context_changed')
        if snap['context_status']=='blocked' or snap['reservation']:raise TaskError('account_blocked')
        return row
    async def pin(self,executor,reservation_id,action_id,action_digest_value):
        # F007 supplies the actual exact proposal/approval verifier. Default deny;
        # fixtures inject a pure fake verifier, never a provider or model.
        self.policy.active_grant(executor)
        if executor.owner_id!=self.state.owner_id or executor.caller_class!='executor' or self.permit_verifier is None:raise PermissionError('Exact permit authority unavailable')
        async with self.state.transaction() as db:
            row,doc=await self._reservation(db,reservation_id)
            if row['company_id'] not in self.policy.active_grant(executor).scope.accounts or not self.permit_verifier(executor,doc,action_id,action_digest_value):raise PermissionError('Exact permit denied')
            if doc['state']!='held' or instant(doc['expires_at'])<=self.clock.now():raise TaskError('reservation_expired')
            doc['state']='pinned';doc['blocking_action_ids']=[action_id];await self._save(db,row,doc,possible_effect=1)
            await CoordinationRepository(db,self.state.owner_id).put('franco.account_permits',action_id,{'reservation_id':reservation_id,'executor_id':executor.caller_id,'action_digest':action_digest_value})
            await self.events.append(db,row['company_id'],'reservation.pinned',{'reservation_id':reservation_id,'action_id':action_id,'state':'pinned'})
            return doc
    async def observe_execution(self,executor,action_id,*,state,evidence_ref):
        self.policy.active_grant(executor)
        if executor.owner_id!=self.state.owner_id or executor.caller_class!='executor':raise PermissionError('Executor evidence required')
        if state not in {'accepted','failed','delivery_unknown'} or not evidence_ref:raise ValueError('Bound execution evidence required')
        async with self.state.transaction() as db:
            permit=await CoordinationRepository(db,self.state.owner_id).load('franco.account_permits',action_id)
            if not permit or permit[1]['executor_id']!=executor.caller_id:raise PermissionError('Permit binding mismatch')
            row,doc=await self._reservation(db,permit[1]['reservation_id'])
            doc['state']='recovery_required' if state=='delivery_unknown' else 'pinned';await self._save(db,row,doc,settled=int(state!='delivery_unknown'))
            await self.events.append(db,row['company_id'],'execution.observed',{'reservation_id':row['reservation_id'],'action_id':action_id,'state':state})
    async def observe_reply(self,operator,reservation_id):
        self.policy.authorize_control(operator)
        if operator.owner_id!=self.state.owner_id:raise PermissionError('Owner mismatch')
        async with self.state.transaction() as db:
            row,doc=await self._reservation(db,reservation_id)
            await db.execute('UPDATE account_controls SET stop_reason=?,epoch=epoch+1,context_revision=context_revision+1 WHERE company_id=?',('account_reply_observed',row['company_id']))
            await db.execute('UPDATE account_reservations SET reply_observed=1 WHERE reservation_id=?',(reservation_id,))
            await self.events.append(db,row['company_id'],'reply.observed',{'reservation_id':reservation_id,'reason':'account_reply_observed'})
    async def native(self,name,value,p,purpose,task_id):
        if name=='franco.reserve_account.v1':return await self.reserve(p,value,task_id,purpose=purpose)
        if name=='franco.renew_reservation.v1':return await self.renew(p,value,purpose=purpose)
        if name=='franco.release_reservation.v1':return await self.release(p,value,purpose=purpose)
        raise TaskError('unsupported_capability')
