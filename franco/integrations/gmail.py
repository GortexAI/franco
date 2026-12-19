"""Gmail / Google Workspace mailbox provider — raw REST, no SDK weight.

Setup (one-time):
1. Google Cloud Console → create a project → enable the Gmail API.
2. OAuth consent screen (internal or testing) → create an OAuth client of
   type "Desktop app". Put its id/secret in .env as GMAIL_CLIENT_ID /
   GMAIL_CLIENT_SECRET.
3. Run ``franco gmail auth`` — opens a browser, stores the refresh token
   in data/gmail_token.json. Done: Franco can send and read.

Deliverability notes: use a mailbox on a dedicated SECONDARY domain (never
your main one), configure SPF/DKIM/DMARC, ramp volume slowly, and watch
Google Postmaster Tools. Franco's outbox pacing + kill switches handle the
rest.
"""

import base64
import json
import logging
import time
import webbrowser
from email.message import EmailMessage
from email.utils import parseaddr,make_msgid

import httpx

from franco.paths import PROJECT_ROOT
from franco.integrations.mail_provider import (
    InboundMessage,
    MailProvider,
    SendResult,
    looks_like_bounce,
)

logger = logging.getLogger("franco.gmail")

TOKEN_FILE = PROJECT_ROOT / "data" / "gmail_token.json"
API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
SCOPE = "https://www.googleapis.com/auth/gmail.modify"
LOOPBACK_PORT = 8765

TIMEOUT = httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=10.0)


def _load_token() -> dict | None:
    try:
        if TOKEN_FILE.is_file():
            data = json.loads(TOKEN_FILE.read_text())
            if isinstance(data, dict) and data.get("refresh_token"):
                return data
    except (OSError, json.JSONDecodeError) as e:
        logger.warning(f"Could not read Gmail token file: {e}")
    return None


def _save_token(data: dict):
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(json.dumps(data, indent=2))
    try:
        TOKEN_FILE.chmod(0o600)
    except OSError:
        pass


class GmailProvider(MailProvider):
    name = "gmail"

    def __init__(self, config, env):
        self.config = config
        self.client_id = getattr(env, "gmail_client_id", "")
        self.client_secret = getattr(env, "gmail_client_secret", "")
        self._access_token = ""
        self._access_expires = 0.0

    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret and _load_token())

    async def _token(self) -> str | None:
        """Valid access token, refreshing via the stored refresh token."""
        if self._access_token and time.time() < self._access_expires - 60:
            return self._access_token
        stored = _load_token()
        if not stored:
            logger.error("Gmail: not authorized. Run 'franco gmail auth'.")
            return None
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                resp = await client.post(TOKEN_URL, data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "refresh_token": stored["refresh_token"],
                    "grant_type": "refresh_token",
                })
        except httpx.HTTPError as e:
            logger.error(f"Gmail token refresh failed: {e}")
            return None
        if resp.status_code != 200:
            logger.error(
                f"Gmail token refresh rejected ({resp.status_code}). "
                "Re-run 'franco gmail auth'."
            )
            return None
        data = resp.json()
        self._access_token = data.get("access_token", "")
        self._access_expires = time.time() + float(data.get("expires_in", 3600))
        return self._access_token or None

    async def _request(self, method: str, path: str, **kwargs):
        token = await self._token()
        if not token:
            return None
        headers = {"Authorization": f"Bearer {token}"}
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                resp = await client.request(
                    method, f"{API_BASE}{path}", headers=headers, **kwargs
                )
        except httpx.HTTPError as e:
            logger.error(f"Gmail request failed ({path}): {e}")
            return None
        if resp.status_code >= 400:
            logger.error(f"Gmail API {resp.status_code} on {path}: {resp.text[:200]}")
            return None
        try:
            return resp.json()
        except ValueError:
            return {}

    async def send_email(
        self,
        to_email: str,
        subject: str,
        body: str,
        thread_ref: str = "",
        in_reply_to: str = "",
        headers: dict[str, str] | None = None,
    ) -> SendResult:
        msg = EmailMessage()
        persona = self.config.persona
        msg["To"] = to_email
        msg["From"] = f"{persona.name} <{persona.email}>" if persona.email else persona.name
        msg["Subject"] = subject
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = in_reply_to
        for name, value in (headers or {}).items():
            msg[name] = value
        if 'Message-ID' not in msg:msg['Message-ID']=make_msgid(domain=(persona.email or 'owner@example.com').split('@')[-1])
        stable_id=str(msg['Message-ID'])
        msg.set_content(body)

        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        payload: dict = {"raw": raw}
        if thread_ref:
            payload["threadId"] = thread_ref

        # Submission has request-local status; token/validation refusal is distinct
        # from connection loss after a possible submission. No raw provider errors.
        token=await self._token()
        if not token:return SendResult(False,error='authentication_required',outcome='definite_rejection',evidence_ref='gmail:pre-submit-auth',rfc_message_id=stable_id)
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT,transport=getattr(self,'transport',None),trust_env=False) as client:
                response=await client.post(API_BASE+'/messages/send',headers={'Authorization':'Bearer '+token},json=payload)
            if response.status_code in {400,401,403,404,413,429}:
                return SendResult(False,error='gmail_submission_refused',outcome='definite_rejection',evidence_ref='gmail:http:'+str(response.status_code),rfc_message_id=stable_id)
            if response.status_code>=400:return SendResult(False,error='gmail_submission_uncertain',outcome='unknown',rfc_message_id=stable_id)
            data=response.json()
            if not isinstance(data,dict) or not isinstance(data.get('id'),str) or not data['id']:raise ValueError('No acknowledged provider id')
        except (httpx.HTTPError,ValueError):return SendResult(False,error='gmail_submission_uncertain',outcome='unknown',rfc_message_id=stable_id)
        return SendResult(True,message_id=stable_id,rfc_message_id=stable_id,provider_message_id=data['id'],thread_ref=data.get('threadId',''),outcome='accepted',evidence_ref='gmail:ack:'+data['id'])

    async def reconcile(self,*,provider_message_id='',rfc_message_id=''):
        # A sent search miss is never conclusive no-effect evidence.
        if not provider_message_id and rfc_message_id:
            result=await self._request('GET','/messages',params={'q':'in:sent rfc822msgid:'+rfc_message_id,'maxResults':2})
            matches=(result or {}).get('messages',[])
            if len(matches)==1:provider_message_id=matches[0].get('id','')
        if provider_message_id:
            result=await self._request('GET','/messages/'+provider_message_id,params={'format':'metadata','metadataHeaders':['Message-ID']})
            headers={h.get('name','').lower():h.get('value','') for h in ((result or {}).get('payload') or {}).get('headers',[])}
            if result and result.get('id')==provider_message_id and 'SENT' in result.get('labelIds',[]) and (not rfc_message_id or headers.get('message-id')==rfc_message_id):
                return SendResult(True,message_id=headers.get('message-id','') or rfc_message_id,rfc_message_id=rfc_message_id,provider_message_id=provider_message_id,thread_ref=result.get('threadId',''),outcome='accepted',evidence_ref='gmail:sent-observation:'+provider_message_id)
        return SendResult(False,error='manual_review_required',outcome='unknown')

    async def get_inbound(self,cursor=None,limit=50):
        from franco.integrations.mail_provider import InboundBatch,mailbox_id
        import json
        account=mailbox_id(self.name,self.config.persona.email)
        adapter=getattr(self,'inbound_connector',None)
        if adapter is None:return InboundBatch(self.name,account,previous_cursor=cursor,cursor=cursor,errors=['durable_gmail_sync_unconfigured'])
        if adapter.connection.provider_account_id.casefold()!=self.config.persona.email.casefold():raise PermissionError('Selected Gmail account mismatch')
        try:bundle=await adapter.next(json.loads(cursor) if cursor else None)
        except ValueError as error:
            expired=getattr(error,'code','')=='gmail_history_expired'
            return InboundBatch(self.name,account,previous_cursor=cursor,cursor=None if expired else cursor,completeness='partial' if expired else 'unknown',errors=['cursor_expired' if expired else 'gmail_read_failed'])
        messages=[]
        for record in bundle.page.records:
            if record.operation=='delete':continue
            meta=bundle.payloads[record.payload_ref]
            if 'INBOX' not in meta['labels']:continue
            reader=getattr(self,'inbound_content_reader',None)
            if reader is None:return InboundBatch(self.name,account,messages,previous_cursor=cursor,cursor=cursor,completeness='partial',errors=['content_access_unconfigured'])
            data=await reader(record.provider_record_id)
            if not data or data.get('id')!=record.provider_record_id:return InboundBatch(self.name,account,messages,previous_cursor=cursor,cursor=cursor,completeness='partial',errors=['message_fetch_failed'])
            msg=self._parse_message(data)
            if msg is None:return InboundBatch(self.name,account,messages,previous_cursor=cursor,cursor=cursor,completeness='partial',errors=['message_parse_failed'])
            messages.append(msg)
        return InboundBatch(self.name,account,messages,previous_cursor=cursor,cursor=json.dumps(bundle.page.proposed_checkpoint.model_dump(mode='json'),sort_keys=True),completeness=bundle.page.coverage.completeness,coverage=bundle.page.coverage.model_dump(mode='json'))

    async def get_replies(self, limit: int = 50) -> list[InboundMessage]:
        listing = await self._request(
            "GET", "/messages",
            params={"q": "in:inbox -from:me newer_than:7d", "maxResults": limit},
        )
        if not listing:
            return []
        out = []
        for stub in listing.get("messages", [])[:limit]:
            data = await self._request(
                "GET", f"/messages/{stub['id']}", params={"format": "full"}
            )
            if not data:
                continue
            msg = self._parse_message(data)
            if msg:
                out.append(msg)
        return out

    @staticmethod
    def _parse_message(data: dict) -> InboundMessage | None:
        payload = data.get("payload") or {}
        headers = {
            h.get("name", "").lower(): h.get("value", "")
            for h in payload.get("headers", [])
        }
        from_email = parseaddr(headers.get("from", ""))[1].lower()
        if not from_email:
            return None
        subject = headers.get("subject", "")
        body = GmailProvider._extract_text(payload) or data.get("snippet", "")
        return InboundMessage(
            provider_id=data.get("id", ""),
            from_email=from_email,
            subject=subject,
            body=body[:5000],
            message_id=headers.get("message-id", ""),
            in_reply_to=headers.get("in-reply-to", ""),
            thread_ref=data.get("threadId", ""),
            date=headers.get("date", ""),
            is_bounce=looks_like_bounce(from_email, subject),
            headers=headers,
        )

    @staticmethod
    def _extract_text(payload: dict) -> str:
        """Depth-first hunt for the text/plain part of a MIME tree."""
        def decode(part) -> str:
            data = (part.get("body") or {}).get("data", "")
            if not data:
                return ""
            try:
                return base64.urlsafe_b64decode(data + "===").decode(errors="replace")
            except Exception:
                return ""

        if payload.get("mimeType", "").startswith("text/plain"):
            return decode(payload)
        for part in payload.get("parts", []) or []:
            text = GmailProvider._extract_text(part)
            if text:
                return text
        if payload.get("mimeType", "").startswith("text/html"):
            import re
            html = decode(payload)
            return re.sub(r"<[^>]+>", " ", html)
        return ""

    async def test_connection(self) -> tuple[bool, str]:
        if not self.client_id or not self.client_secret:
            return False, "GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET missing from .env"
        if not _load_token():
            return False, "Not authorized yet — run 'franco gmail auth'"
        data = await self._request("GET", "/profile")
        if data and data.get("emailAddress"):
            return True, f"Connected as {data['emailAddress']}"
        return False, "Token refresh or profile fetch failed"


def run_auth_flow(client_id: str, client_secret: str) -> bool:
    """One-time OAuth (installed-app loopback). Blocks until the browser
    round-trip completes; stores the refresh token for GmailProvider."""
    import http.server
    import secrets
    import threading
    import urllib.parse

    if not client_id or not client_secret:
        print("  Set GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET in .env first.")
        print("  (Google Cloud Console → APIs → Credentials → OAuth client, Desktop app)")
        return False

    state = secrets.token_urlsafe(16)
    redirect_uri = f"http://localhost:{LOOPBACK_PORT}"
    auth_url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    })

    result: dict = {}
    done = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if query.get("state", [""])[0] != state:
                self.send_response(400); self.end_headers()
                return
            result["code"] = query.get("code", [""])[0]
            result["error"] = query.get("error", [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(
                b"<h2>Franco is connected to Gmail.</h2>You can close this tab.")
            done.set()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("localhost", LOOPBACK_PORT), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    print(f"\n  Opening browser for Google sign-in...\n  {auth_url}\n")
    webbrowser.open(auth_url)
    if not done.wait(timeout=300):
        server.shutdown()
        print("  Timed out waiting for the browser round-trip.")
        return False
    server.shutdown()

    if result.get("error") or not result.get("code"):
        print(f"  Authorization failed: {result.get('error') or 'no code returned'}")
        return False

    resp = httpx.post(TOKEN_URL, data={
        "client_id": client_id,
        "client_secret": client_secret,
        "code": result["code"],
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }, timeout=30)
    if resp.status_code != 200:
        print(f"  Token exchange failed ({resp.status_code}): {resp.text[:200]}")
        return False
    data = resp.json()
    if not data.get("refresh_token"):
        print("  Google returned no refresh token. Remove Franco from your"
              " account's third-party access list and retry.")
        return False
    _save_token({
        "refresh_token": data["refresh_token"],
        "scope": data.get("scope", SCOPE),
        "obtained_at": int(time.time()),
    })
    print(f"  ✓ Gmail authorized. Token stored at {TOKEN_FILE}")
    return True
