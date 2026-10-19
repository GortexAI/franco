"""Durable owner-local inbound records before model work; shared inbox storage."""
import json,hashlib
from dataclasses import asdict
from datetime import timedelta
from uuid import uuid4
from gortex_axi.tasks.runtime import stamp,instant,TaskError
from gortex_axi.config import Clock
from franco.coordination.repository import one,rows,CoordinationRepository
from franco.coordination.admission import WriterAdmission
from franco.integrations.mail_provider import InboundMessage

class Inbox:
 def __init__(self,state,provider,account):self.state=state;self.provider=provider;self.account=account;self.clock=state.clock or Clock();self.producer='mail:'+provider+':'+account
 async def initialize(self):await WriterAdmission(self.state).initialize()
 async def cursor(self):
  await self.initialize()
  async with self.state.transaction() as db:
   record=await CoordinationRepository(db,self.state.owner_id).load('franco.mailbox_cursor',self.producer)
   return record[1]['cursor'] if record else None
 async def ingest(self,batch,*,after_records=None):
  await self.initialize();batch.validate()
  if batch.provider!=self.provider or batch.account_id!=self.account:raise PermissionError('Inbound mailbox/provider mismatch')
  async with self.state.transaction() as db:
   repo=CoordinationRepository(db,self.state.owner_id);old=await repo.load('franco.mailbox_cursor',self.producer);cursor=old[1]['cursor'] if old else None
   if batch.previous_cursor!=cursor:raise TaskError('mailbox_cursor_conflict')
   for message in batch.messages:
    value=asdict(message);raw=json.dumps(value,sort_keys=True);digest=hashlib.sha256(raw.encode()).hexdigest()
    prior=await one(db,'SELECT digest FROM axi_inbox WHERE producer_id=? AND event_id=?',(self.producer,message.provider_id))
    if prior:
     if prior[0]!=digest:raise TaskError('inbound_identity_conflict')
     continue
    await db.execute('INSERT INTO axi_inbox VALUES (?,?,?,?)',(self.producer,message.provider_id,digest,raw))
    await db.execute("INSERT INTO franco_inbox_work(producer_id,event_id,state) VALUES (?,?,'pending')",(self.producer,message.provider_id))
   if after_records:await after_records(db)
   if not batch.errors or batch.errors==['cursor_expired']:await repo.put('franco.mailbox_cursor',self.producer,{'cursor':batch.cursor},expected_revision=old[0] if old else 0)
   await self.coverage(db,batch.completeness,batch.errors,batch.coverage)
 async def coverage(self,db,completeness,errors=(),coverage=None):
  repo=CoordinationRepository(db,self.state.owner_id);old=await repo.load('franco.inbox_coverage',self.account)
  value={'provider':self.provider,'account_id':self.account,'completeness':completeness,'errors':list(errors),'coverage':coverage or {},'observed_at':stamp(self.clock.now()),'valid_until':stamp(self.clock.now()+timedelta(seconds=60))}
  await repo.put('franco.inbox_coverage',self.account,value,expected_revision=old[0] if old else 0)
 async def pending(self,limit=100):
  async with self.state.transaction() as db:
   now=stamp(self.clock.now());items=await rows(db,"SELECT i.event_id,i.event FROM axi_inbox i JOIN franco_inbox_work w USING(producer_id,event_id) WHERE i.producer_id=? AND (w.state='pending' OR w.state='processing' AND w.claim_until<=?) ORDER BY i.rowid LIMIT ?",(self.producer,now,limit))
   return [(r['event_id'],InboundMessage(**json.loads(r['event']))) for r in items]
 async def claim(self,event_id):
  async with self.state.transaction() as db:
   token=uuid4().hex;cursor=await db.execute("UPDATE franco_inbox_work SET state='processing',attempts=attempts+1,claim_token=?,claim_until=? WHERE producer_id=? AND event_id=? AND (state='pending' OR state='processing' AND claim_until<=?)",(token,stamp(self.clock.now()+timedelta(seconds=120)),self.producer,event_id,stamp(self.clock.now())))
   return token if cursor.rowcount==1 else None
 async def acknowledge(self,event_id,token,*,success,error=None,db=None):
  async with self.state.transaction(db) as tx:
   cursor=await tx.execute("UPDATE franco_inbox_work SET state=?,last_error=?,claim_token=NULL,claim_until=NULL WHERE producer_id=? AND event_id=? AND state='processing' AND claim_token=?",('processed' if success else 'pending',None if success else (error or 'processing_failed')[:100],self.producer,event_id,token))
   if cursor.rowcount!=1:raise TaskError('inbound_claim_fenced')
 async def complete(self):
  async with self.state.transaction() as db:
   coverage=await CoordinationRepository(db,self.state.owner_id).load('franco.inbox_coverage',self.account)
   pending=await one(db,"SELECT 1 FROM franco_inbox_work WHERE producer_id=? AND state!='processed'",(self.producer,))
   return bool(coverage and coverage[1]['completeness']=='complete' and instant(coverage[1]['valid_until'])>self.clock.now() and not pending)
