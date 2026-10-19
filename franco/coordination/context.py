"""Scoped authoritative account reads. Snapshot findings never authorize sending."""
from datetime import timedelta
import json
from uuid import uuid4
from gortex_axi.auth import Scope
from gortex_axi.contracts.canonical import action_digest
from gortex_axi.tasks.runtime import TaskError,stamp,instant
from franco.events import coverage
from .repository import CoordinationRepository,one,rows

STOP={'replied','opted_out','lost','meeting','closed','paused','suppressed'}
KNOWN_OUTBOX={'pending_review','approved','sent','rejected','cancelled','failed','paused','dispatching','delivery_unknown','accepted'}

class AccountContext:
    def __init__(self,state,policy,clock):self.state=state;self.policy=policy;self.clock=clock
    def authorize(self,principal,capability,purpose,companies,*,effect='read'):
        if principal.owner_id!=self.state.owner_id:raise PermissionError('Owner mismatch')
        return self.policy.authorize(principal,capability,purpose,scope=Scope(accounts=set(companies)),effect=effect)
    async def configure_fixture_coverage(self,operator,company_id,*,provider='fake',ttl_seconds=300):
        self.policy.authorize_control(operator)
        if operator.owner_id!=self.state.owner_id:raise PermissionError('Owner mismatch')
        if provider!='fake':raise PermissionError('Only fake-provider coordination coverage enabled')
        async with self.state.transaction() as db:
            company=await one(db,'SELECT * FROM companies WHERE id=?',(company_id,))
            if not company:raise TaskError('account_not_found')
            repo=CoordinationRepository(db,self.state.owner_id)
            old=await repo.load('franco.coverage',company_id)
            await repo.put('franco.coverage',company_id,{'provider':provider,'coordination_supported':True,'valid_until':stamp(self.clock.now()+timedelta(seconds=ttl_seconds))},expected_revision=old[0] if old else 0)
            for prospect in await rows(db,'SELECT * FROM prospects WHERE company_id=?',(company_id,)):
                key=prospect['id'];old=await repo.load('franco.identities',key)
                await repo.put('franco.identities',key,{'digest':self.identity_digest(prospect),'observed_at':stamp(self.clock.now()),'valid_until':stamp(self.clock.now()+timedelta(seconds=ttl_seconds))},expected_revision=old[0] if old else 0)
    @staticmethod
    def identity_digest(p):return action_digest({k:p[k] for k in ['id','company_id','email','first_name','last_name','linkedin_url']})
    async def target(self,db,p,*,require_current=False):
        company=await one(db,'SELECT id,name FROM companies WHERE id=?',(p['company_id'],))
        record=await CoordinationRepository(db,self.state.owner_id).load('franco.identities',p['id'])
        current=record and record[1]['digest']==self.identity_digest(p) and instant(record[1]['valid_until'])>self.clock.now()
        if require_current and record and not current:raise TaskError('identity_stale',recovery='refresh_context')
        observed=record[1]['observed_at'] if current else None
        claims=[{'kind':'email','value':p['email'],'provider':None,'source_ref':'prospect:'+p['id'],'observed_at':observed,'validity':'current' if current else 'unknown'}] if p['email'] else []
        return {'company_id':p['company_id'],'company_name':company['name'] or company['id'],'prospect_id':p['id'],'person_name':(' '.join([p['first_name'] or '',p['last_name'] or '']).strip() or None),'identity_refs':['prospect:'+p['id']],'status':p['status'] or 'unknown','qualification':'not_assessed','identity_claims':claims}
    async def inspect(self,principal,company_id,prospect_id=None,*,purpose='gtm.warm_path',db=None,capability='franco.account_context.v2'):
        self.authorize(principal,capability,purpose,[company_id])
        async with self.state.transaction(db) as tx:return await self.snapshot(tx,company_id,prospect_id)
    async def snapshot(self,db,company_id,prospect_id=None):
        company=await one(db,'SELECT * FROM companies WHERE id=?',(company_id,))
        if not company:raise TaskError('account_not_found',status=404)
        await db.execute('INSERT OR IGNORE INTO account_controls(company_id) VALUES (?)',(company_id,))
        control=await one(db,'SELECT * FROM account_controls WHERE company_id=?',(company_id,))
        prospects=await rows(db,'SELECT * FROM prospects WHERE company_id=? ORDER BY id',(company_id,))
        if prospect_id and prospect_id not in {p['id'] for p in prospects}:raise TaskError('target_account_mismatch')
        selected=[p for p in prospects if not prospect_id or p['id']==prospect_id]
        targets=[await self.target(db,p,require_current=bool(prospect_id)) for p in selected[:100]]
        outbox=await rows(db,'SELECT o.* FROM outbox o JOIN prospects p ON p.id=o.prospect_id WHERE p.company_id=? ORDER BY o.id',(company_id,))
        settings=await rows(db,"SELECT key,value FROM settings WHERE key IN ('sending_paused','coordination_required') ORDER BY key")
        keys={company['domain']}
        for p in prospects:
            keys.add(p['email']);keys.add((p['email'] or '').rsplit('@',1)[-1])
        suppressions=await rows(db,'SELECT value FROM suppressions WHERE value IN ('+','.join('?' for _ in keys)+')',list(keys)) if keys else []
        repo=CoordinationRepository(db,self.state.owner_id);access=await repo.load('franco.coverage',company_id)
        supported=bool(access and access[1]['coordination_supported'] and instant(access[1]['valid_until'])>self.clock.now())
        reservation=await one(db,"SELECT * FROM account_reservations WHERE company_id=? AND state IN ('held','pinned','recovery_required')",(company_id,))
        reasons=[];blocked=bool(control['stop_reason'] or suppressions or any(p['status'] in STOP for p in prospects) or any(s['key']=='sending_paused' and s['value'] for s in settings))
        if blocked:reasons.append(control['stop_reason'] or 'account_stop_or_suppression')
        active=bool(reservation or any(o['status'] in {'pending_review','approved','dispatching','delivery_unknown','accepted'} for o in outbox) or any(p['status'] in {'queued','contacted'} for p in prospects))
        if active:reasons.append('existing_account_work')
        unknown=not supported or not prospects or any(o['status'] not in KNOWN_OUTBOX for o in outbox)
        if not supported:reasons.append('provider_coordination_unsupported')
        if not prospects:reasons.append('no_selected_targets')
        if any(o['status'] in {'dispatching','delivery_unknown'} for o in outbox):reasons.append('delivery_unresolved')
        now=stamp(self.clock.now())
        version=action_digest({'company':{k:company[k] for k in ['id','domain','owner','campaign_key']},'prospects':[{k:p[k] for k in ['id','company_id','email','first_name','last_name','linkedin_url','status','updated_at','campaign_admission','research_origin']} for p in prospects],'control':dict(control),'queue':[{k:o[k] for k in ['id','status','revision','to_email','subject','body','send_at']} for o in outbox],'settings':[dict(s) for s in settings],'suppressions':[s[0] for s in suppressions],'coverage':{'provider':access[1]['provider'],'supported':supported} if access else None})
        return {'status':'retrieved','observed_at':now,'company_id':company_id,'selected_targets':targets,'context_status':'blocked' if blocked else 'active' if active else 'unknown' if unknown else 'clear','context_version':version,'valid_until':stamp(self.clock.now()+timedelta(seconds=30)),'reasons':reasons,'coverage':coverage(now,supported,[] if supported else ['Provider coordination access is unverified or stale']),'reservation':json.loads(reservation['document']) if reservation else None,'blocking_attempts':[],'send_authorized':False}
    async def list_targets(self,principal,value,purpose):
        grant=self.policy.active_grant(principal);companies=sorted(grant.scope.accounts if 'company_ids' not in value else set(value['company_ids']))
        self.authorize(principal,'franco.list_targets.v1',purpose,companies)
        if value.get('qualification_filters'):raise TaskError('unsupported_filter',recovery='replan')
        signature=action_digest({'companies':companies,'statuses':value.get('status_filters'),'purpose':purpose});after=''
        async with self.state.transaction() as db:
            repo=CoordinationRepository(db,self.state.owner_id)
            if value.get('cursor'):
                cursor=await repo.load('franco.target_cursors',value['cursor'])
                if not cursor:raise TaskError('event_cursor_expired',recovery='refresh_context')
                doc=cursor[1]
                if (doc['caller'],doc['grant'],doc['revision'],doc['query'])!=(principal.caller_id,principal.grant_id,principal.grant_revision,signature) or instant(doc['expires'])<=self.clock.now():raise TaskError('event_cursor_expired',recovery='refresh_context')
                after=doc['after']
            found=[]
            if companies:
                query='SELECT * FROM prospects WHERE id>? AND company_id IN ('+','.join('?' for _ in companies)+')';args=[after,*companies]
                if 'status_filters' in value:
                    if not value['status_filters']:companies=[]
                    else:query+=' AND status IN ('+','.join('?' for _ in value['status_filters'])+')';args+=value['status_filters']
                if companies:found=await rows(db,query+' ORDER BY id LIMIT ?',[*args,value['limit']+1])
            more=len(found)>value['limit'];found=found[:value['limit']];token=None
            if more:
                token='cursor_'+uuid4().hex
                await repo.put('franco.target_cursors',token,{'caller':principal.caller_id,'grant':principal.grant_id,'revision':principal.grant_revision,'query':signature,'after':found[-1]['id'],'expires':stamp(self.clock.now()+timedelta(hours=1))})
            now=stamp(self.clock.now());return {'status':'retrieved','observed_at':now,'targets':[await self.target(db,p) for p in found],'next_cursor':token,'coverage':coverage(now)}
