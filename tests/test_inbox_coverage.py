import asyncio,json,base64,pytest
from types import SimpleNamespace
from tests.test_dispatch import fixture
from franco.inbox import Inbox
from franco.integrations.mail_provider import InboundBatch,InboundMessage,mailbox_id
from franco.integrations.smtp_mail import SmtpImapProvider
from franco.coordination.repository import one
from gortex_axi.tasks import TaskError

@pytest.mark.asyncio
async def test_partial_or_failed_read_does_not_satisfy_sender_barrier(fixture):
 s,c,p,d,i=fixture;box=Inbox(s,'fake',d.account)
 await box.ingest(InboundBatch('fake',d.account,completeness='partial',errors=['second_page_failed']))
 with pytest.raises(TaskError,match='reply_coverage_unknown'):await d.execute(i,1)
 assert not await box.complete() and p.calls==0
 await box.ingest(InboundBatch('fake',d.account,completeness='complete'))
 assert await box.complete()
@pytest.mark.asyncio
async def test_namespaced_ids_durable_before_processing_and_atomic_cursor(fixture):
 s,c,p,d,i=fixture;message=InboundMessage('same-provider-id','person@a.example.com',body='Synthetic response')
 a=Inbox(s,'fake',d.account);b=Inbox(s,'fake','other-mailbox')
 async def die(db):raise RuntimeError('synthetic before commit')
 batch=InboundBatch('fake',d.account,[message],cursor='page2',completeness='partial')
 with pytest.raises(RuntimeError):await a.ingest(batch,after_records=die)
 assert await a.cursor() is None
 await a.ingest(batch);await b.ingest(InboundBatch('fake','other-mailbox',[message],cursor='other',completeness='complete'))
 assert await a.cursor()=='page2';assert len(await a.pending())==len(await b.pending())==1
 with pytest.raises(PermissionError):await a.ingest(InboundBatch('fake','wrong-mailbox',completeness='complete'))
 # Duplicate delivery at current cursor does not add a work item.
 await a.ingest(InboundBatch('fake',d.account,[message],previous_cursor='page2',cursor='done',completeness='complete'))
 async with s.transaction() as db:assert (await one(db,'SELECT COUNT(*) FROM axi_inbox'))[0]==2
 token=await a.claim(message.provider_id);await a.acknowledge(message.provider_id,token,success=False,error='model_unavailable');assert len(await a.pending())==1
@pytest.mark.asyncio
async def test_imap_uid_readonly_peek_no_unseen_and_uidvalidity_recovery(fixture,monkeypatch):
 s,c,p,d,i=fixture;calls=[];validity=['40'];seen=[b'1',b'2']
 raw=b'From: person@example.com\r\nTo: owner@example.com\r\nSubject: Synthetic reply\r\nMessage-ID: <reply@example.com>\r\n\r\nA synthetic note.'
 class Imap:
  def __init__(self,*a):pass
  def login(self,*a):pass
  def select(self,*a,**kw):calls.append(('select',kw));assert kw=={'readonly':True};return 'OK',[]
  def response(self,key):return key,[validity[0].encode()]
  def uid(self,op,*args):
   calls.append((op,args))
   if op=='search':assert 'UNSEEN' not in args;return 'OK',[b' '.join(seen)]
   assert args[-1]=='(BODY.PEEK[])';return 'OK',[(b'1 BODY',raw)]
  def logout(self):pass
 monkeypatch.setattr('imaplib.IMAP4_SSL',Imap);provider=SmtpImapProvider(c,SimpleNamespace())
 first=await provider.get_inbound(limit=1);assert first.completeness=='partial' and first.messages[0].provider_id=='uid:40:1'
 second=await provider.get_inbound(cursor=first.cursor);assert second.completeness=='complete' and second.messages[0].provider_id=='uid:40:2'
 # Long outages and already-read mail are repaired by UID, not a seven-day/UNSEEN filter.
 validity[0]='41';resync=await provider.get_inbound(cursor=second.cursor);assert len(resync.messages)==2 and resync.coverage['uidvalidity_reset']
@pytest.mark.asyncio
async def test_gmail_history_gap_and_partial_content_fail_do_not_advance(fixture):
 from franco.integrations.gmail import GmailProvider
 from gortex_axi.connectors.gmail import GmailError
 s,c,p,d,i=fixture;g=GmailProvider(c,SimpleNamespace())
 class Expired:
  connection=SimpleNamespace(provider_account_id='owner@example.com')
  async def next(self,cp):raise GmailError('gmail_history_expired')
 g.inbound_connector=Expired();batch=await g.get_inbound(cursor='{}');assert batch.completeness=='partial' and batch.errors==['cursor_expired'] and batch.cursor is None
 box=Inbox(s,'gmail',mailbox_id('gmail',c.persona.email));await box.ingest(InboundBatch('gmail',box.account,previous_cursor=None,cursor='{}',completeness='partial'))
 await box.ingest(batch);assert await box.cursor() is None and not await box.complete()
@pytest.mark.asyncio
async def test_inbound_pending_work_blocks_current_complete_coverage(fixture):
 s,c,p,d,i=fixture;box=Inbox(s,'fake',d.account);await box.ingest(InboundBatch('fake',d.account,[InboundMessage('known','person@a.example.com',body='Wait')],completeness='complete'))
 with pytest.raises(TaskError,match='reply_processing_pending'):await d.execute(i,1)
 assert p.calls==0
