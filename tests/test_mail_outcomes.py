import base64,json,pytest,httpx
from types import SimpleNamespace
from tests.test_dispatch import fixture
from franco.integrations.mail_provider import SendResult
from franco.integrations.gmail import GmailProvider
from franco.integrations.smtp_mail import SmtpImapProvider
from franco.coordination.repository import one

@pytest.mark.asyncio
async def test_legacy_false_and_lost_response_remain_unknown(fixture):
 s,c,p,d,i=fixture;p.error=True;r=await d.execute(i,1);assert r['state']=='delivery_unknown'
 again=await d.execute(i,1);assert again['state']=='delivery_unknown' and p.calls==1
 r=await d.reconcile(r['action_id']);assert r['state']=='delivery_unknown' and r['reconciliation_required']
 with pytest.raises(Exception):await d.execute(i,1,retry_failed=True)
@pytest.mark.asyncio
async def test_definite_refusal_only_allows_explicit_fresh_attempt_same_action(fixture):
 s,c,p,d,i=fixture
 async def refuse(*a,**kw):p.calls+=1;return SendResult(False,error='refused before effect',outcome='definite_rejection',evidence_ref='fake:no-effect')
 p.send_email=refuse;r=await d.execute(i,1);assert r['state']=='failed'
 assert (await d.execute(i,1))['state']=='failed' and p.calls==1
 async def accept(*a,**kw):p.calls+=1;return SendResult(True,message_id='<rfc@example.com>',provider_message_id='provider-2',outcome='accepted',evidence_ref='fake:ack')
 p.send_email=accept;retry=await d.execute(i,1,retry_failed=True);assert retry['state']=='accepted' and retry['action_id']==r['action_id'] and retry['attempt_id']!=r['attempt_id'] and p.calls==2
@pytest.mark.asyncio
async def test_gmail_ack_does_not_need_followup_metadata_and_malformed_is_unknown(fixture):
 s,c,p,d,i=fixture;g=GmailProvider(c,SimpleNamespace());g._token=lambda: _token()
 seen=[]
 def wire(req):
  seen.append(req);data=json.loads(req.content);assert b'Message-ID:' in base64.urlsafe_b64decode(data['raw']);return httpx.Response(200,json={'id':'gmail-provider-id','threadId':'thread'})
 g.transport=httpx.MockTransport(wire);r=await g.send_email('person@example.com','Synthetic','Synthetic body',headers={'Message-ID':'<stable@example.com>'})
 assert r.certainty()=='accepted' and r.provider_message_id=='gmail-provider-id' and r.message_id=='<stable@example.com>' and len(seen)==1
 g.transport=httpx.MockTransport(lambda req:httpx.Response(200,json={}));assert (await g.send_email('person@example.com','Synthetic','Synthetic body')).certainty()=='unknown'
 g.transport=httpx.MockTransport(lambda req:httpx.Response(403,json={'error':'synthetic refusal'}));assert (await g.send_email('person@example.com','Synthetic','Synthetic body')).certainty()=='definite_rejection'
async def _token():return 'public-fake-token'
@pytest.mark.asyncio
async def test_gmail_sent_lookup_miss_not_proof_and_smtp_loss_unknown(fixture,monkeypatch):
 s,c,p,d,i=fixture;g=GmailProvider(c,SimpleNamespace())
 async def miss(*a,**kw):return {'messages':[]}
 g._request=miss;assert (await g.reconcile(rfc_message_id='<stable@example.com>')).certainty()=='unknown'
 smtp=SmtpImapProvider(c,SimpleNamespace())
 async def lost(*a,**kw):raise ConnectionError('synthetic after possible DATA')
 monkeypatch.setattr('aiosmtplib.send',lost)
 r=await smtp.send_email('person@example.com','Synthetic','Synthetic body');assert r.certainty()=='unknown'
@pytest.mark.asyncio
async def test_crash_after_ack_commit_failure_recovers_by_evidence_not_resend(fixture):
 s,c,p,d,i=fixture;original=d.record
 async def die(*a,**kw):raise RuntimeError('synthetic process death after ack')
 d.record=die
 with pytest.raises(RuntimeError):await d.execute(i,1)
 assert p.calls==1 and (await s.get_outbox_item(i))['status']=='dispatching'
 d.record=original
 async with s.transaction() as db:await db.execute("UPDATE axi_attempts SET lease_until='2020-01-01T00:00:00Z'")
 async def lookup(**kw):return SendResult(True,message_id='fake-message',outcome='accepted',evidence_ref='fake:independent-journal')
 p.reconcile=lookup
 async with s.transaction() as db:action=(await one(db,'SELECT action_id FROM axi_actions'))[0]
 r=await d.reconcile(action);assert r['state']=='accepted' and p.calls==1
