"""Mail provider abstraction — Franco owns its sending, Instantly optional.

A MailProvider gives Franco full inbox control: send, read replies,
thread. Two native providers ship:

- ``gmail``  — a Google Workspace / Gmail mailbox via the Gmail REST API
  (recommended: a real mailbox on a dedicated secondary domain is the
  most deliverable way to send <50 cold emails/day).
- ``smtp``   — any mailbox that speaks SMTP + IMAP (AgentMail, Fastmail,
  a Workspace app-mailbox, self-hosted). Configuration via .env.

``instantly`` remains supported through the legacy Sender/Handler path —
it isn't a MailProvider because Instantly owns sequencing/sending itself.
"""

import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

logger = logging.getLogger("franco.mail")

NATIVE_PROVIDERS = ("gmail", "smtp")


@dataclass
class SendResult:
    ok: bool
    message_id: str = ""     # RFC Message-ID (or provider id) of the sent mail
    thread_ref: str = ""     # provider thread handle (Gmail threadId, etc.)
    error: str = ""
    outcome: str = ""       # accepted / definite_rejection / unknown
    provider_message_id: str = ""
    rfc_message_id: str = ""
    evidence_ref: str | None = None

    def certainty(self):
        if self.outcome not in {'','accepted','definite_rejection','unknown'}:return 'unknown'
        if self.outcome=='definite_rejection':return self.outcome if self.evidence_ref else 'unknown'
        if self.outcome=='accepted':return self.outcome if self.evidence_ref and (self.provider_message_id or self.message_id) else 'unknown'
        # Conservative compatibility: a legacy negative is never proof of no effect.
        if self.outcome=='unknown':return 'unknown'
        return 'accepted' if self.ok and self.message_id else 'unknown'


@dataclass
class InboundMessage:
    provider_id: str         # provider-unique id, used for reply dedup
    from_email: str
    subject: str = ""
    body: str = ""
    message_id: str = ""     # RFC Message-ID header
    in_reply_to: str = ""    # RFC In-Reply-To header (bounce/thread matching)
    thread_ref: str = ""
    date: str = ""
    is_bounce: bool = False
    headers: dict = field(default_factory=dict)


def mailbox_id(provider,identity):
    from gortex_axi.contracts.canonical import action_digest
    return 'mail_'+action_digest({'provider':provider,'identity':identity})[7:31]

@dataclass
class InboundBatch:
    provider:str
    account_id:str
    messages:list[InboundMessage]=field(default_factory=list)
    previous_cursor:str|None=None
    cursor:str|None=None
    completeness:str='unknown'
    errors:list[str]=field(default_factory=list)
    coverage:dict=field(default_factory=dict)
    def validate(self):
        if self.completeness not in {'complete','partial','unknown'} or not self.provider or not self.account_id or len(self.messages)>100 or len(self.errors)>30 or any(not isinstance(m,InboundMessage) or not m.provider_id or len(m.provider_id)>1024 or len(m.body)>250000 for m in self.messages):raise ValueError('Bounded namespaced inbound batch required')
        if self.completeness=='complete' and self.errors:raise ValueError('Errorful read cannot claim complete coverage')
        if any(v is not None and (not isinstance(v,str) or len(v)>16384) for v in [self.previous_cursor,self.cursor]):raise ValueError('Bounded inbound checkpoint required')
        return self


BOUNCE_SENDERS = ("mailer-daemon", "postmaster", "mail delivery subsystem")
BOUNCE_SUBJECTS = (
    "delivery status notification", "undeliverable", "returned mail",
    "delivery failure", "failure notice", "could not be delivered",
    "delivery incomplete", "address not found",
)


def looks_like_bounce(from_email: str, subject: str) -> bool:
    """A *candidate* bounce. Anyone can send a message that looks like one,
    so the handler only acts on it after matching it to an email Franco
    actually sent (see parse_bounce and referenced_ids)."""
    f = (from_email or "").lower()
    s = (subject or "").lower()
    return any(m in f for m in BOUNCE_SENDERS) or any(m in s for m in BOUNCE_SUBJECTS)


_DSN_RECIPIENT = re.compile(
    r"^(?:final|original)-recipient:\s*rfc822;\s*<?([^>\s]+@[^>\s]+)>?", re.I | re.M)
_DSN_STATUS = re.compile(r"^status:\s*([245])\.\d{1,3}\.\d{1,3}", re.I | re.M)
_ADDRESS = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")
_TRANSIENT = ("delay", "will retry", "'ll retry", "keep trying", "still trying",
              "temporary problem", "temporarily", "try again later")


@dataclass
class BounceInfo:
    recipients: set[str]      # addresses the report says failed ("" set if none found)
    permanent: bool           # False for "delayed, still trying" (4.x.x) notices


def parse_bounce(msg: "InboundMessage") -> BounceInfo:
    """Who a delivery report says failed, and whether it gave up.

    Uses the RFC 3464 fields when the text carries them (Final-Recipient,
    Status), else the addresses in the text and its wording.
    """
    text = f"{msg.subject}\n{msg.body}"
    recipients = {a.lower() for a in _DSN_RECIPIENT.findall(text)}
    if not recipients:
        recipients = {a.lower().strip(".") for a in _ADDRESS.findall(msg.body or "")}
    statuses = _DSN_STATUS.findall(text)
    if statuses:
        permanent = "5" in statuses
    else:
        lowered = text.lower()
        permanent = not any(hint in lowered for hint in _TRANSIENT)
    return BounceInfo(recipients=recipients, permanent=permanent)


def referenced_ids(msg: "InboundMessage") -> list[str]:
    """Message-IDs the report points back to (In-Reply-To, then References)."""
    ids = [msg.in_reply_to] if msg.in_reply_to else []
    refs = (msg.headers or {}).get("references", "")
    ids += [r for r in re.findall(r"<[^>]+>", refs) if r not in ids]
    return [i.strip() for i in ids if i.strip()]


class MailProvider(ABC):
    """A mailbox Franco can send from and read replies out of."""

    name: str = "base"

    @abstractmethod
    def is_configured(self) -> bool:
        """Whether required credentials are present (no network)."""

    @abstractmethod
    async def send_email(
        self,
        to_email: str,
        subject: str,
        body: str,
        thread_ref: str = "",
        in_reply_to: str = "",
        headers: dict[str, str] | None = None,
    ) -> SendResult:
        """Send one plain-text email. Reply threading when refs are given;
        ``headers`` adds extra ones (e.g. List-Unsubscribe)."""

    async def reconcile(self, *, provider_message_id='', rfc_message_id='') -> SendResult:
        return SendResult(False,error='manual_review_required',outcome='unknown')

    def mailbox_account_id(self):
        return mailbox_id(self.name,getattr(getattr(self,'config',None),'persona',type('P',(),{'email':''})()).email)
    async def get_inbound(self,cursor=None,limit=50):
        # Old list-only providers cannot assert complete reply coverage.
        try:messages=await self.get_replies(limit=limit)
        except Exception:messages=[]
        return InboundBatch(self.name,self.mailbox_account_id(),messages,previous_cursor=cursor,cursor=cursor,errors=['legacy_coverage_unverified'])

    @abstractmethod
    async def get_replies(self, limit: int = 50) -> list[InboundMessage]:
        """Fetch recent inbound messages (dedup is the caller's job)."""

    @abstractmethod
    async def test_connection(self) -> tuple[bool, str]:
        """Cheap end-to-end credential check. Returns (ok, detail)."""


def get_mail_provider(config, env) -> MailProvider | None:
    """Build the configured native provider, or None for instantly/unknown."""
    provider = (config.channels.email.provider or "").strip().lower()
    if provider == "gmail":
        from franco.integrations.gmail import GmailProvider
        return GmailProvider(config, env)
    if provider == "smtp":
        from franco.integrations.smtp_mail import SmtpImapProvider
        return SmtpImapProvider(config, env)
    return None
