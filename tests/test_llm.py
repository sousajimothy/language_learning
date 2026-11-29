"""
Tests for german_pipeline.llm — model selection, parameter fallback and error
mapping. No network: a fake client raises real openai exception types.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from german_pipeline import llm  # noqa: E402

_REQ = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")


def _status_error(cls, status: int, message: str, code: str | None = None, param: str | None = None):
    body = {"message": message, "type": "invalid_request_error", "code": code, "param": param}
    return cls(message, response=httpx.Response(status, request=_REQ), body=body)


def _reply(text: str):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


class FakeClient:
    """Records every create() call; raises the queued errors first, then replies."""

    def __init__(self, errors=(), reply='{"ok": true}', models=()):
        self.errors = list(errors)
        self.calls: list[dict] = []
        self._reply = reply
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.models = SimpleNamespace(list=lambda: [SimpleNamespace(id=m) for m in models])

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self.errors:
            raise self.errors.pop(0)
        return _reply(self._reply)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in ("OPENAI_MODEL", "OPENAI_AGENT_MODEL", "OPENAI_FAST_MODEL"):
        monkeypatch.delenv(var, raising=False)
    llm.reset_client()
    yield
    llm.reset_client()


def _use(monkeypatch, client):
    monkeypatch.setattr(llm, "_client", client)
    return client


# ── model selection ───────────────────────────────────────────────────────────

def test_model_defaults_and_overrides(monkeypatch):
    assert llm.model_for() == llm.DEFAULT_MODEL
    assert llm.model_for("agent") == llm.DEFAULT_MODEL
    monkeypatch.setenv("OPENAI_MODEL", "model-main")
    assert llm.model_for("fast") == "model-main"          # falls back to OPENAI_MODEL
    monkeypatch.setenv("OPENAI_FAST_MODEL", "model-fast")
    assert llm.model_for("fast") == "model-fast"
    assert llm.model_for("agent") == "model-main"
    with pytest.raises(ValueError):
        llm.model_for("nope")


def test_create_uses_configured_model(monkeypatch):
    monkeypatch.setenv("OPENAI_AGENT_MODEL", "agent-model")
    fake = _use(monkeypatch, FakeClient())
    llm.create(purpose="agent", messages=[])
    assert fake.calls[0]["model"] == "agent-model"


# ── unsupported-parameter fallback ────────────────────────────────────────────

def test_drops_param_named_in_error_and_retries(monkeypatch):
    err = _status_error(openai.BadRequestError, 400,
                        "Unsupported parameter: 'temperature' is not supported with this model.",
                        code="unsupported_parameter", param="temperature")
    fake = _use(monkeypatch, FakeClient(errors=[err]))
    llm.create(messages=[], temperature=0, reasoning_effort="low")
    assert "temperature" in fake.calls[0]
    assert "temperature" not in fake.calls[1] and fake.calls[1]["reasoning_effort"] == "low"


def test_drops_param_found_only_in_message(monkeypatch):
    err = _status_error(openai.BadRequestError, 400, "Unrecognized request argument supplied: reasoning_effort")
    fake = _use(monkeypatch, FakeClient(errors=[err]))
    llm.create(messages=[], reasoning_effort="none", stream=True)
    assert "reasoning_effort" not in fake.calls[1] and fake.calls[1]["stream"] is True


def test_json_mode_survives_rejected_response_format(monkeypatch):
    err = _status_error(openai.BadRequestError, 400, "response_format json_object is not supported",
                        param="response_format")
    fake = _use(monkeypatch, FakeClient(errors=[err], reply='```json\n{"vocabulary": [1]}\n```'))
    text = llm.complete("Return JSON.", "x", json_mode=True)
    assert "response_format" in fake.calls[0] and "response_format" not in fake.calls[1]
    assert llm.parse_json(text) == {"vocabulary": [1]}


def test_other_bad_requests_are_not_retried(monkeypatch):
    err = _status_error(openai.BadRequestError, 400, "messages: must not be empty")
    fake = _use(monkeypatch, FakeClient(errors=[err]))
    with pytest.raises(llm.LLMError) as ei:
        llm.create(messages=[], temperature=0)
    assert len(fake.calls) == 1 and ei.value.kind == "unknown"


# ── error mapping ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("exc,kind,needle", [
    (_status_error(openai.AuthenticationError, 401, "Incorrect API key provided", code="invalid_api_key"),
     "auth", "api-keys"),
    (_status_error(openai.NotFoundError, 404, "The model `gpt-4o` does not exist or you do not have access to it.",
                   code="model_not_found"), "model", "OPENAI_MODEL"),
    (_status_error(openai.BadRequestError, 400, "The model gpt-4o has been deprecated and shut down."),
     "model", "OPENAI_MODEL"),
    (_status_error(openai.RateLimitError, 429, "You exceeded your current quota", code="insufficient_quota"),
     "quota", "billing"),
    (_status_error(openai.RateLimitError, 429, "Rate limit reached"), "rate_limit", "Wait"),
    (openai.APIConnectionError(request=_REQ), "network", "internet"),
])
def test_friendly_error_kinds(exc, kind, needle):
    err = llm.friendly_error(exc, model="gpt-4o")
    assert err.kind == kind
    assert needle in str(err)
    assert isinstance(err, RuntimeError)  # existing callers that catch RuntimeError keep working


def test_create_wraps_errors(monkeypatch):
    err = _status_error(openai.AuthenticationError, 401, "Incorrect API key provided")
    _use(monkeypatch, FakeClient(errors=[err]))
    with pytest.raises(llm.LLMError) as ei:
        llm.complete("s", "u")
    assert ei.value.kind == "auth" and "Incorrect API key" in ei.value.detail


def test_missing_key_is_a_config_error(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    with pytest.raises(llm.LLMError) as ei:
        llm.get_client()
    assert ei.value.kind == "config" and ".env" in str(ei.value)


# ── connection check ──────────────────────────────────────────────────────────

def test_check_connection_ok(monkeypatch):
    _use(monkeypatch, FakeClient(reply="OK"))
    res = llm.check_connection()
    assert res["ok"] and res["model"] == llm.DEFAULT_MODEL and "OK" in res["message"]


def test_check_connection_lists_models_on_model_error(monkeypatch):
    err = _status_error(openai.NotFoundError, 404, "model not found", code="model_not_found")
    _use(monkeypatch, FakeClient(errors=[err], models=["gpt-6-luna", "gpt-6.2-sol", "whisper-1"]))
    res = llm.check_connection()
    assert not res["ok"] and res["kind"] == "model"
    assert "gpt-6-luna, gpt-6.2-sol" in res["message"] and "whisper" not in res["message"]


def test_check_connection_auth_failure(monkeypatch):
    _use(monkeypatch, FakeClient(errors=[_status_error(openai.AuthenticationError, 401, "bad key")]))
    res = llm.check_connection()
    assert not res["ok"] and res["kind"] == "auth"


# ── parse_json ────────────────────────────────────────────────────────────────

def test_parse_json_tolerates_fences_and_prose():
    assert llm.parse_json('{"a": 1}') == {"a": 1}
    assert llm.parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert llm.parse_json('Here you go: {"a": {"b": 2}} Done.') == {"a": {"b": 2}}
    with pytest.raises(ValueError):
        llm.parse_json("no json here")
