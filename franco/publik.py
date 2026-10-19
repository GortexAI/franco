"""publik API as Franco's third brain provider (``brain.provider: publik``).

Based on publik's reference module (https://publikhq.com/sdk/publik.py.md).
publik is OpenAI-compatible at https://publikhq.com/api/v1 and billed per
use from a publik balance, so it suits people with neither a Claude nor a
ChatGPT plan. It is opt-in like Codex: Franco never switches to it, or away
from it, on its own.

Resolution order for the key: PUBLIK_API_KEY / PUBLIK_API_BASE_URL env >
this app's credential file > nothing (the operator runs `franco publik link`,
which shows DISCLOSURE and provisions only after a yes). Keys are never
printed or logged.
"""

import json
import os
import platform
import socket
import sys
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path

APP_SLUG = "franco"
DEFAULT_BASE_URL = "https://publikhq.com/api/v1"
# Ask for a tier, never a vendor model name.
MODELS = {"fast": "publik-fast", "balanced": "publik-balanced", "smart": "publik-smart"}
DEFAULT_MODEL = MODELS["balanced"]
# Show this and get a yes BEFORE provision().
DISCLOSURE = (
    "This app can use publik API for its AI features: no key to paste, priced per use in dollars from a publik balance that starts at $0.00. "
    "Linking this computer to a publik account gives $0.05 of free use, once. Your prompts go through publik's servers to the model; you can switch to your own key at any time."
)
UNLINKED_MESSAGE = (
    "publik API isn't set up on this computer yet. Run 'franco publik link' "
    "(or switch brain.provider back to claude)."
)


def app_version() -> str:
    try:
        from importlib.metadata import version
        return version("franco")
    except Exception:
        return "0.0.0"


def _app_token() -> str:
    """Public by design (it can only mint capped keys attributed to this app), so
    publik-app-token.txt ships inside the package and is read from this module's
    folder or the nearest parent. PUBLIK_APP_TOKEN in the environment overrides it."""
    env = os.environ.get("PUBLIK_APP_TOKEN", "").strip()
    if env:
        return env
    for d in Path(__file__).resolve().parents:
        f = d / "publik-app-token.txt"
        if f.exists():
            return f.read_text().strip()
    return ""


def credential_path() -> Path:
    """~/Library/Application Support/publik/apps/<slug>.json, %LOCALAPPDATA%\\publik\\apps\\<slug>.json, ~/.config/publik/apps/<slug>.json"""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "publik" / "apps" / f"{APP_SLUG}.json"


def read_credential():
    try:
        c = json.loads(credential_path().read_text())
        return c if str(c.get("key", "")).startswith("pk_") else None
    except (OSError, ValueError, AttributeError):
        return None


def _write_credential(c: dict) -> None:
    p = credential_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(c, f, indent=2)
    os.chmod(p, 0o600)


def resolve() -> tuple[str, str] | None:
    """(base_url, key) to call publik with, or None when not set up."""
    if os.environ.get("PUBLIK_API_KEY"):
        return (os.environ.get("PUBLIK_API_BASE_URL", DEFAULT_BASE_URL), os.environ["PUBLIK_API_KEY"])
    c = read_credential()
    if c:
        return (c.get("base_url") or DEFAULT_BASE_URL, c["key"])
    return None


def _post(url: str, body: dict):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"content-type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


def provision() -> dict:
    """Call only after the user accepted DISCLOSURE. Raises RuntimeError with a readable message."""
    token = _app_token()
    if not token.startswith("pat_"):
        raise RuntimeError("This build has no publik API app token. Use claude or codex for now.")
    prior = read_credential() or {}
    install_id = prior.get("install_id") or str(uuid.uuid4())
    os_name = {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")
    for _ in range(2):
        try:
            status, body = _post(f"{DEFAULT_BASE_URL}/installs", {
                "app_token": token, "app_slug": APP_SLUG, "app_version": app_version(), "os": os_name,
                "arch": platform.machine()[:16], "device_name": socket.gethostname()[:120],
                "install_id": install_id, "disclosure_version": 1, "dialects": ["chat_completions"],
            })
        except (OSError, ValueError) as e:
            raise RuntimeError(f"Could not reach publik API ({type(e).__name__}). Check your network and try again.")
        key = body.get("key") or (prior.get("key") if status == 200 else None)
        if status in (200, 201) and key:
            c = {
                "key": key, "base_url": body.get("base_url", DEFAULT_BASE_URL),
                "install_id": body.get("install_id", install_id), "claim_url": body.get("claim_url"),
                "claim_state": body.get("claim_state", "anonymous"),
                "add_credit_url": (body.get("wallet") or {}).get("add_credit_url"),
                "cost_sentence": (body.get("disclosure") or {}).get("cost"),
                "balance_micros": body.get("balance_micros"),
            }
            _write_credential(c)  # the key reaches disk before anything else sees it
            return c
        if status == 200 or (body.get("error") or {}).get("type") == "install_revoked":
            install_id, prior = str(uuid.uuid4()), {}
            continue
        raise RuntimeError((body.get("error") or {}).get("message") or f"publik API could not set up this computer ({status}). Use claude or codex for now.")
    raise RuntimeError("publik API could not set up this computer. Use claude or codex for now.")


def self_test() -> str:
    """Builder check, run by the BUILT app: start it with PUBLIK_SELF_TEST=1, print this line, exit.
    It provisions for real; the builder who runs it is the consent."""
    try:
        return f"publik self-test: ok {APP_SLUG} {app_version()} (install {provision()['install_id'][:8]})"
    except Exception as e:  # a readable RuntimeError, or the network
        return f"publik self-test: failed: {e}"


def balance_line(micros, claim_state="anonymous") -> str:
    """First-run card, line 1. Then keep it live from the x-publik-balance header. A new install is $0.00 until it is linked."""
    if micros is None:
        return ""
    dollars = f"${micros / 1_000_000:.2f}"
    return f"{dollars} · link this computer for $0.05 of free use" if micros == 0 and claim_state == "anonymous" else f"{dollars} of publik balance"


def top_up_url_from_402(body) -> tuple:
    """A 402 renders its message plus exactly ONE link: this one."""
    e = (body or {}).get("error") or {}
    return e.get("message", "Not enough publik API balance."), e.get("top_up_url")


def card(balance_micros=None) -> dict:
    """What the first-run card shows (no key): the balance line, publik's
    cost sentence verbatim, and one button. ``balance_micros`` is the latest
    x-publik-balance seen, if newer than the credential's."""
    c = read_credential()
    if not c:
        return {"linked": False}
    claimed = c.get("claim_state") == "claimed"
    micros = balance_micros if balance_micros is not None else c.get("balance_micros")
    return {
        "linked": True,
        "balance_line": balance_line(micros, c.get("claim_state") or "anonymous"),
        "cost_sentence": c.get("cost_sentence") or "",
        "button": "Add a plan or pack" if claimed else "Sign in with publik",
        "button_url": (c.get("add_credit_url") if claimed else c.get("claim_url")) or "",
    }


class PublikError(Exception):
    """A failed publik call. ``kind``: unlinked | balance (402) | auth |
    transient | request. Messages never carry a key."""

    def __init__(self, kind: str, message: str, top_up_url: str = ""):
        super().__init__(message)
        self.kind = kind
        self.top_up_url = top_up_url or ""

    @property
    def retryable(self) -> bool:
        return self.kind == "transient"


@dataclass
class PublikResult:
    text: str
    model: str
    usage: dict = field(default_factory=dict)
    charge_micros: int = 0
    balance_micros: int | None = None
    request_id: str = ""


def _int_header(headers, name):
    try:
        return int(headers.get(name))
    except (TypeError, ValueError):
        return None


async def complete(prompt: str, model: str = DEFAULT_MODEL, timeout: float = 300) -> PublikResult:
    """One chat completion. No tools are offered, matching Franco's other
    providers: prompts carry untrusted text and Franco only needs text back."""
    import httpx

    creds = resolve()
    if not creds:
        raise PublikError("unlinked", UNLINKED_MESSAGE)
    base_url, key = creds
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.post(
                f"{base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "content-type": "application/json"},
                json={"model": model, "messages": [{"role": "user", "content": prompt}]},
            )
    except httpx.HTTPError as e:
        raise PublikError("transient", f"Could not reach publik API ({type(e).__name__}).")
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code == 402:
        message, top_up_url = top_up_url_from_402(body)
        raise PublikError("balance", message, top_up_url or "")
    if r.status_code >= 400:
        message = ((body.get("error") or {}).get("message") if isinstance(body, dict) else "") \
            or f"publik API answered {r.status_code}."
        if r.status_code in (401, 403):
            raise PublikError("auth", f"{message} Run 'franco publik link' to set this computer up again.")
        if r.status_code == 429 or r.status_code >= 500:
            raise PublikError("transient", message)
        raise PublikError("request", message)
    try:
        choice = body["choices"][0]["message"]
        text = choice.get("content") or ""
    except (KeyError, IndexError, TypeError, AttributeError):
        raise PublikError("transient", "publik API returned an unexpected response.")
    usage = body.get("usage") or {}
    return PublikResult(
        text=text,
        model=str(body.get("model") or model),
        usage={
            "input_tokens": int(usage.get("prompt_tokens") or 0),
            "output_tokens": int(usage.get("completion_tokens") or 0),
        },
        charge_micros=_int_header(r.headers, "x-publik-charge-micros") or 0,
        balance_micros=_int_header(r.headers, "x-publik-balance"),
        request_id=str(body.get("id") or ""),
    )


class PublikQuotaClient:
    """publik is billed per use, not by plan windows: there's no utilization
    to read, so budgets fall back to Franco's own daily call count."""

    async def get_utilization(self):
        return None
