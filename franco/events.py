"""Scoped domain pull stream over AXI outbox and authenticated durable cursors."""
from datetime import datetime,timezone,timedelta
from uuid import uuid4
import json
from gortex_axi.auth import Scope
from gortex_axi.contracts import Event
from gortex_axi.contracts.canonical import action_digest
from gortex_axi.tasks.runtime import TaskError,stamp,instant
from franco.coordination.repository import CoordinationRepository,one,rows

ALLOWED_PAYLOAD={'state','epoch','reservation_id','action_id','attempt_id','admission_id','prospect_id','reason','operation_id','disposition'}

def coverage(now,complete=True,limitations=()):
    return {'completeness':'complete' if complete else 'unknown','observed_at':now,'requested_from':None,'requested_to':None,'available_from':None,'available_to':None,'limitations':list(limitations),'gaps':[]}


class DomainEvents:
    def __init__(self,state,policy,clock):self.state=state;self.policy=policy;self.clock=clock
    async def append(self,db,company_id,event_type,payload,*,event_id=None,trace_id=None,causation_id=None,operation_id=None):
        repo=CoordinationRepository(db,self.state.owner_id);await repo._check()
        if not set(payload)<=ALLOWED_PAYLOAD:raise ValueError('Private/unreviewed event payload field')
        if any(type(v) not in {str,int,bool,type(None)} or isinstance(v,str) and len(v)>500 for v in payload.values()):raise ValueError('Bounded minimal event payload required')
        event_id=event_id or 'event_'+uuid4().hex
        prior=await one(db,"SELECT payload FROM axi_outbox WHERE producer_id='franco' AND event_id=?",(event_id,))
        if prior:
            event=json.loads(prior[0])
            if event['event_type']!=event_type or event['resource_refs']!=[company_id] or event['payload']!=payload:raise TaskError('event_identity_conflict')
            return event
        now=stamp(self.clock.now())
        cursor=await db.execute('INSERT INTO franco_domain_events(event_id,company_id,event_type,occurred_at) VALUES (?,?,?,?)',(event_id,company_id,event_type,now));seq=cursor.lastrowid
        event={'event_id':event_id,'schema_version':'axi.event.v1','producer_id':'franco','event_type':event_type,'aggregate_type':'account','aggregate_id':company_id,'aggregate_revision':seq,'sequence':seq,'occurred_at':now,'observed_at':now,'resource_refs':[company_id],'payload':dict(payload)}
        for key,value in [('trace_id',trace_id),('causation_id',causation_id),('action_id',operation_id)]:
            if value is not None:event[key]=value
        await repo.append_event(event)
        worker=getattr(self.state,'warm_workflow_worker',None)
        if worker:worker.wake()
        return event

    async def read(self,principal,purpose,*,company_ids=None,event_types=None,cursor=None,limit=100):
        if type(limit) is not int or not 1<=limit<=100:raise ValueError('Bounded event page required')
        grant=self.policy.active_grant(principal)
        companies=sorted(grant.scope.accounts if company_ids is None else set(company_ids))
        self.policy.authorize(principal,'franco.list_events.v1',purpose,scope=Scope(accounts=companies),effect='read')
        if principal.owner_id!=self.state.owner_id:raise PermissionError('Owner mismatch')
        fingerprint=action_digest({'companies':companies,'types':event_types,'purpose':purpose})
        now=stamp(self.clock.now());sequence=0
        async with self.state.transaction() as db:
            repo=CoordinationRepository(db,self.state.owner_id)
            if cursor:
                record=await repo.load('franco.event_cursors',cursor)
                if not record:raise TaskError('event_cursor_expired',recovery='refresh_context')
                doc=record[1]
                if (doc['caller_id'],doc['grant_id'],doc['grant_revision'],doc['query'])!=(principal.caller_id,principal.grant_id,principal.grant_revision,fingerprint) or instant(doc['expires_at'])<=self.clock.now():raise TaskError('event_cursor_expired',recovery='refresh_context')
                sequence=doc['sequence']
            floor=(await one(db,'SELECT first_sequence FROM franco_event_retention WHERE singleton=1'))[0]
            if sequence<floor-1:raise TaskError('event_cursor_expired',recovery='refresh_context')
            values=[]
            if companies and event_types!=[]:
                query="SELECT e.sequence,o.payload FROM franco_domain_events e JOIN axi_outbox o ON o.producer_id='franco' AND o.event_id=e.event_id WHERE e.sequence>? AND e.company_id IN ("+','.join('?' for _ in companies)+')'
                args=[sequence,*companies]
                if event_types:
                    query+=' AND e.event_type IN ('+','.join('?' for _ in event_types)+')';args+=list(event_types)
                values=await rows(db,query+' ORDER BY e.sequence LIMIT ?',[*args,limit])
            delivered=values[-1][0] if values else sequence
            token='cursor_'+uuid4().hex
            await repo.put('franco.event_cursors',token,{'caller_id':principal.caller_id,'grant_id':principal.grant_id,'grant_revision':principal.grant_revision,'query':fingerprint,'sequence':delivered,'acknowledged':False,'expires_at':stamp(self.clock.now()+timedelta(hours=1))})
            return {'status':'retrieved','observed_at':now,'events':[json.loads(row[1]) for row in values],'next_cursor':token,'coverage':coverage(now),'retention_boundary':now}

    async def acknowledge(self,principal,cursor):
        self.policy.active_grant(principal)
        if principal.owner_id!=self.state.owner_id:raise PermissionError('Owner mismatch')
        async with self.state.transaction() as db:
            repo=CoordinationRepository(db,self.state.owner_id);current=await repo.load('franco.event_cursors',cursor)
            if not current:raise TaskError('event_cursor_expired')
            revision,doc=current
            if (doc['caller_id'],doc['grant_id'],doc['grant_revision'])!=(principal.caller_id,principal.grant_id,principal.grant_revision):raise PermissionError('Cursor authority changed')
            if instant(doc['expires_at'])<=self.clock.now():raise TaskError('event_cursor_expired')
            if not doc['acknowledged']:
                doc['acknowledged']=True;await repo.put('franco.event_cursors',cursor,doc,expected_revision=revision)
            return {'acknowledged':doc['sequence']}
