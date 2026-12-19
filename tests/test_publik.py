"""publik API as the third brain provider: opt-in, tier models only, keys
never printed, a 402 pauses with exactly one top-up link, and the built app
answers PUBLIK_SELF_TEST with one line."""

import json
import os
import subprocess
import sys
import tempfile

import httpx
import pytest
import pytest_asyncio
from pydantic import ValidationError

import franco.publik as publik
from franco.brain import BRAIN_STATUS_KEY, PUBLIK_BALANCE_KEY, Brain, parse_brain_status
from franco.config import BrainConfig
from franco.state import StateManager

KEY = "pk_test_secret_do_not_print"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    """Each test gets its own credential file and no publik env."""
    monkeypatch.setattr(publik, "credential_path", lambda: tmp_path / "publik" / "franco.json")
    for name in ("PUBLIK_API_KEY", "PUBLIK_API_BASE_URL", "PUBLIK_APP_TOKEN"):
        monkeypatch.delenv(name, raising=False)


@pytest_asyncio.fixture
async def state():
    with tempfile.TemporaryDirectory() as tmpdir:
        sm = StateManager(os.path.join(tmpdir, "test.db"))
        await sm.init_db()
        yield sm


def _link(**extra):
    publik._write_credential({"key": KEY, "base_url": "https://publik.test/api/v1",
                              "install_id": "abcd1234-0000", "claim_state": "anonymous",
                              "claim_url": "https://publik.test/claim/x",
                              "cost_sentence": "About $0.001 per email.",
                              "balance_micros": 0, **extra})


def _mock_http(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


# ── config ──


def test_publik_is_opt_in_and_takes_tier_models_only():
    assert BrainConfig().provider == "claude"
    assert BrainConfig(provider="publik").model == ""
    assert BrainConfig(provider="publik", model="publik-smart").model == "publik-smart"
    with pytest.raises(ValidationError):
        BrainConfig(provider="publik", model="gpt-5.5")


# ── credentials ──


def test_credential_file_is_private_and_env_overrides_it(monkeypatch):
    assert publik.resolve() is None
    _link()
    path = publik.credential_path()
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert publik.resolve() == ("https://publik.test/api/v1", KEY)
    monkeypatch.setenv("PUBLIK_API_KEY", "pk_env")
    assert publik.resolve() == (publik.DEFAULT_BASE_URL, "pk_env")


def test_card_never_carries_the_key():
    assert publik.card() == {"linked": False}
    _link()
    card = publik.card()
    assert card["balance_line"].startswith("$0.00")
    assert card["button"] == "Sign in with publik"
    assert card["button_url"] == "https://publik.test/claim/x"
    assert KEY not in json.dumps(card)
    _link(claim_state="claimed", add_credit_url="https://publik.test/topup")
    card = publik.card(1_250_000)
    assert card["balance_line"] == "$1.25 of publik balance"
    assert (card["button"], card["button_url"]) == ("Add a plan or pack", "https://publik.test/topup")


def test_provision_needs_an_app_token(monkeypatch, tmp_path):
    monkeypatch.setattr(publik, "_app_token", lambda: "")
    with pytest.raises(RuntimeError, match="no publik API app token"):
        publik.provision()
    assert publik.self_test().startswith("publik self-test: failed: ")


# ── calls ──


@pytest.mark.asyncio
async def test_complete_sends_a_tier_model_with_no_tools(monkeypatch):
    _link()
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, headers={"x-publik-charge-micros": "120",
                                            "x-publik-balance": "49880"},
                              json={"id": "req_1", "model": "publik-fast",
                                    "choices": [{"message": {"content": "hi"}}],
                                    "usage": {"prompt_tokens": 9, "completion_tokens": 2}})

    _mock_http(monkeypatch, handler)
    result = await publik.complete("hello", model="publik-fast")
    assert seen["auth"] == f"Bearer {KEY}"
    assert seen["body"]["model"] == "publik-fast"
    assert "tools" not in seen["body"]
    assert (result.text, result.charge_micros, result.balance_micros) == ("hi", 120, 49880)
    assert result.usage == {"input_tokens": 9, "output_tokens": 2}


@pytest.mark.asyncio
async def test_brain_records_publik_usage_and_balance(state, monkeypatch):
    _link()
    _mock_http(monkeypatch, lambda r: httpx.Response(
        200, headers={"x-publik-charge-micros": "300", "x-publik-balance": "40000"},
        json={"id": "req_2", "model": "publik-balanced",
              "choices": [{"message": {"content": "FRANCO_READY"}}],
              "usage": {"prompt_tokens": 5, "completion_tokens": 1}}))
    brain = Brain(state, BrainConfig(provider="publik"))
    assert brain.model == "publik-balanced"
    assert await brain.preflight() == ""
    assert await brain.think("Respond with exactly: FRANCO_READY", agent="setup") == "FRANCO_READY"
    assert await state.get_usage_today(provider="publik") == 1
    assert await state.get_usage_today(provider="claude") == 0
    rows = await state.usage_by_provider(days=1)
    assert [r["provider"] for r in rows] == ["publik"]
    assert await state.get_setting(PUBLIK_BALANCE_KEY) == "40000"


@pytest.mark.asyncio
async def test_unlinked_brain_pauses_instead_of_falling_back(state, monkeypatch):
    brain = Brain(state, BrainConfig(provider="publik"))
    problem = await brain.preflight()
    assert "franco publik link" in problem
    status = parse_brain_status(await state.get_setting(BRAIN_STATUS_KEY))
    assert (status["provider"], status["status"], status["kind"]) == ("publik", "paused", "unlinked")
    _link()
    assert await brain.preflight() == ""  # linking clears it at once
    assert parse_brain_status(await state.get_setting(BRAIN_STATUS_KEY))["status"] == "ok"


@pytest.mark.asyncio
async def test_402_pauses_with_one_top_up_link_and_no_retries(state, monkeypatch):
    _link()
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(402, json={"error": {
            "message": "Not enough publik balance.", "top_up_url": "https://publik.test/topup"}})

    _mock_http(monkeypatch, handler)
    brain = Brain(state, BrainConfig(provider="publik"))
    assert await brain.think("hi") == ""
    assert len(calls) == 1
    status = parse_brain_status(await state.get_setting(BRAIN_STATUS_KEY))
    assert status["reason"] == "Not enough publik balance."
    assert status["top_up_url"] == "https://publik.test/topup"
    assert KEY not in json.dumps(status)
    assert await brain.think("again") == ""  # paused: no second request
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_transient_failures_retry_a_bounded_number_of_times(state, monkeypatch):
    _link()
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503, json={"error": {"message": "busy"}})

    _mock_http(monkeypatch, handler)
    monkeypatch.setattr("franco.brain.RETRY_BASE_DELAY", 0)
    brain = Brain(state, BrainConfig(provider="publik"))
    assert await brain.think("hi", max_retries=2) == ""
    assert len(calls) == 3
    assert parse_brain_status(await state.get_setting(BRAIN_STATUS_KEY)) == {}


# ── built app ──


def test_self_test_runs_before_anything_else(tmp_path):
    """PUBLIK_SELF_TEST short-circuits the CLI with one line, even with no
    franco home and no subcommand (no app token here, so it fails cleanly)."""
    env = {**os.environ, "PUBLIK_SELF_TEST": "1", "PUBLIK_APP_TOKEN": "not-a-token",
           "FRANCO_HOME": str(tmp_path)}
    out = subprocess.run([sys.executable, "-m", "franco"], env=env, cwd=tmp_path,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0
    lines = out.stdout.strip().splitlines()
    assert lines == ["publik self-test: failed: This build has no publik API app token. "
                     "Use claude or codex for now."]
