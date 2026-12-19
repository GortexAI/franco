"""Generic SMTP + IMAP mailbox provider.

Works with any real mailbox: AgentMail (their IMAP/SMTP relay), Fastmail,
a Google Workspace account with an app password, or self-hosted mail.

.env:
    SMTP_HOST=            IMAP_HOST=
    SMTP_PORT=587         IMAP_PORT=993
    SMTP_USERNAME=        IMAP_USERNAME=   (defaults to SMTP_USERNAME)
    SMTP_PASSWORD=        IMAP_PASSWORD=   (defaults to SMTP_PASSWORD)

Sends as the configured persona (name + email). IMAP polling fetches
UNSEEN inbox messages and marks them seen after retrieval.
"""

import asyncio
import email
import email.policy
import imaplib
import logging
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr

import aiosmtplib

from franco.integrations.mail_provider import (
    InboundMessage,
    MailProvider,
    SendResult,
    looks_like_bounce,
)

logger = logging.getLogger("franco.smtp")


class SmtpImapProvider(MailProvider):
    name = "smtp"

    def __init__(self, config, env):
        self.config = config
        self.smtp_host = getattr(env, "smtp_host", "")
        self.smtp_port = int(getattr(env, "smtp_port", 587) or 587)
        self.smtp_user = getattr(env, "smtp_username", "")
        self.smtp_pass = getattr(env, "smtp_password", "")
        self.imap_host = getattr(env, "imap_host", "") or self.smtp_host
        self.imap_port = int(getattr(env, "imap_port", 993) or 993)
        self.imap_user = getattr(env, "imap_username", "") or self.smtp_user
        self.imap_pass = getattr(env, "imap_password", "") or self.smtp_pass

    def is_configured(self) -> bool:
        return bool(self.smtp_host and self.smtp_user and self.smtp_pass)

    async def send_email(
        self,
        to_email: str,
        subject: str,
        body: str,
        thread_ref: str = "",
        in_reply_to: str = "",
        headers: dict[str, str] | None = None,
    ) -> SendResult:
        persona = self.config.persona
        msg = EmailMessage()
        msg["To"] = to_email
        msg["From"] = f"{persona.name} <{persona.email or self.smtp_user}>"
        msg["Subject"] = subject
        message_id = (headers or {}).get("Message-ID") or make_msgid(domain=(persona.email or self.smtp_user).split("@")[-1])
        msg["Message-ID"] = message_id
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = in_reply_to
        for name, value in (headers or {}).items():
            if name.lower()!='message-id':msg[name] = value
        msg.set_content(body)

        try:
            refused,ack=await aiosmtplib.send(
                msg,
                hostname=self.smtp_host,
                port=self.smtp_port,
                username=self.smtp_user,
                password=self.smtp_pass,
                start_tls=(self.smtp_port == 587),
                use_tls=(self.smtp_port == 465),
                timeout=30,
            )
        except (aiosmtplib.errors.SMTPRecipientsRefused,aiosmtplib.errors.SMTPAuthenticationError,aiosmtplib.errors.SMTPDataError) as exc:
            return SendResult(False,error=type(exc).__name__,outcome='definite_rejection',evidence_ref='smtp:explicit-refusal',rfc_message_id=message_id)
        except Exception:
            return SendResult(False,error='smtp_submission_uncertain',outcome='unknown',rfc_message_id=message_id)
        if refused:return SendResult(False,error='smtp_recipient_refused',outcome='definite_rejection',evidence_ref='smtp:recipient-refusal',rfc_message_id=message_id)
        if not ack:return SendResult(False,error='smtp_ack_missing',outcome='unknown',rfc_message_id=message_id)
        return SendResult(True,message_id=message_id,rfc_message_id=message_id,thread_ref=message_id,outcome='accepted',evidence_ref='smtp:data-accepted')

    async def get_inbound(self,cursor=None,limit=50):
        return await asyncio.get_running_loop().run_in_executor(None,self._fetch_batch,cursor,limit)

    async def get_replies(self,limit=50):
        return (await self.get_inbound(limit=limit)).messages

    def _fetch_batch(self,cursor,limit):
        import json
        from franco.integrations.mail_provider import InboundBatch,mailbox_id
        account=mailbox_id(self.name,self.config.persona.email);out=[];last=0;validity=None;conn=None
        try:
            if type(limit) is not int or not 1<=limit<=100:raise ValueError('Bounded IMAP batch required')
            prior=json.loads(cursor) if cursor else {};conn=imaplib.IMAP4_SSL(self.imap_host,self.imap_port)
            conn.login(self.imap_user,self.imap_pass)
            status,_=conn.select('INBOX',readonly=True)
            if status!='OK':raise ValueError('mailbox_unavailable')
            _,values=conn.response('UIDVALIDITY');validity=values[0].decode() if values and values[0] else None
            if not validity or not validity.isdigit():raise ValueError('uidvalidity_unknown')
            reset=bool(prior and prior.get('uidvalidity')!=validity);last=int(prior.get('last_uid',0)) if not reset else 0
            status,values=conn.uid('search',None,'UID',str(last+1)+':*')
            if status!='OK':raise ValueError('uid_search_failed')
            ids=sorted({int(v) for v in (values[0] or b'').split() if int(v)>last})
            for uid in ids[:limit]:
                status,parts=conn.uid('fetch',str(uid),'(BODY.PEEK[])')
                if status!='OK' or not parts or not isinstance(parts[0],tuple):raise ValueError('partial_message_fetch')
                if len(parts[0][1])>250000:raise ValueError('message_too_large')
                message=self._parse_rfc822(parts[0][1])
                if message is None:raise ValueError('message_parse_failed')
                message.provider_id='uid:'+validity+':'+str(uid);out.append(message);last=uid
            complete=len(ids)<=limit
            return InboundBatch(self.name,account,out,previous_cursor=cursor,cursor=json.dumps({'uidvalidity':validity,'last_uid':last}),completeness='complete' if complete else 'partial',coverage={'collection':'retained INBOX snapshot','uidvalidity_reset':reset,'excluded':['other folders','previously deleted mail'],'no_unseen_filter':True})
        except Exception:
            return InboundBatch(self.name,account,out,previous_cursor=cursor,cursor=cursor,completeness='unknown',errors=['imap_incomplete_read'])
        finally:
            if conn:
                try:conn.logout()
                except Exception:pass

    @staticmethod
    def _parse_rfc822(raw: bytes) -> InboundMessage | None:
        try:
            msg = email.message_from_bytes(raw, policy=email.policy.default)
        except Exception:
            return None
        from_email = parseaddr(str(msg.get("From", "")))[1].lower()
        if not from_email:
            return None
        subject = str(msg.get("Subject", ""))

        body = ""
        try:
            part = msg.get_body(preferencelist=("plain", "html"))
            if part is not None:
                body = part.get_content()
                if part.get_content_type() == "text/html":
                    import re
                    body = re.sub(r"<[^>]+>", " ", body)
        except Exception:
            pass

        message_id = str(msg.get("Message-ID", "")).strip()
        return InboundMessage(
            provider_id=message_id or f"{from_email}:{subject}",
            from_email=from_email,
            subject=subject,
            body=(body or "")[:5000],
            message_id=message_id,
            in_reply_to=str(msg.get("In-Reply-To", "")).strip(),
            thread_ref=str(msg.get("In-Reply-To", "")).strip(),
            date=str(msg.get("Date", "")),
            is_bounce=looks_like_bounce(from_email, subject),
            headers={k.lower(): str(msg.get(k, "")) for k in
                     ("References", "Content-Type", "Auto-Submitted") if msg.get(k)},
        )

    async def test_connection(self) -> tuple[bool, str]:
        if not self.is_configured():
            return False, "SMTP_HOST / SMTP_USERNAME / SMTP_PASSWORD missing from .env"
        # SMTP handshake
        try:
            smtp = aiosmtplib.SMTP(
                hostname=self.smtp_host, port=self.smtp_port,
                start_tls=(self.smtp_port == 587),
                use_tls=(self.smtp_port == 465), timeout=15,
            )
            await smtp.connect()
            await smtp.login(self.smtp_user, self.smtp_pass)
            await smtp.quit()
        except Exception as e:
            return False, f"SMTP login failed: {str(e)[:200]}"
        # IMAP handshake
        loop = asyncio.get_event_loop()

        def _imap_check():
            conn = imaplib.IMAP4_SSL(self.imap_host, self.imap_port)
            try:
                conn.login(self.imap_user, self.imap_pass)
            finally:
                try:
                    conn.logout()
                except Exception:
                    pass

        try:
            await loop.run_in_executor(None, _imap_check)
        except Exception as e:
            return False, f"SMTP OK but IMAP login failed: {str(e)[:200]}"
        return True, f"SMTP + IMAP connected as {self.smtp_user}"
