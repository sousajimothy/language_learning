"""
german_pipeline.llm
~~~~~~~~~~~~~~~~~~~
The one place that knows how to talk to OpenAI.

* **Model choice** comes from the environment (``.env``), never hard-coded at
  call sites:

  =====================  ==================================  =====================
  Variable               Used for                             Default
  =====================  ==================================  =====================
  ``OPENAI_MODEL``       vocab enrichment, chat import        ``DEFAULT_MODEL``
  ``OPENAI_AGENT_MODEL`` AI Agent (tools + streaming)         ``OPENAI_MODEL``
  ``OPENAI_FAST_MODEL``  tiny jobs (conversation titles)      ``OPENAI_MODEL``
  =====================  ==================================  =====================

* **Parameter differences between model generations** are absorbed here: if the
  API rejects a parameter as unsupported (e.g. ``temperature`` or
  ``reasoning_effort`` on a model that doesn't take it), that parameter is
  dropped and the request is retried.

* **Errors** are turned into :class:`LLMError` with a plain-English, actionable
  message (bad key, retired model, no credit, no network) so pages can show
  ``str(err)`` instead of a stack trace.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Optional

from dotenv import load_dotenv

load_dotenv()

# OpenAI lists gpt-6-luna as the replacement for gpt-4o / gpt-4o-mini / gpt-4.1,
# which shut down on 2027-01-14 (https://developers.openai.com/api/docs/deprecations).
DEFAULT_MODEL = "gpt-6-luna"

_PURPOSE_ENV = {
    "default": "OPENAI_MODEL",
    "agent": "OPENAI_AGENT_MODEL",
    "fast": "OPENAI_FAST_MODEL",
}

# Parameters that may be dropped automatically when a model rejects them.
_DROPPABLE = (
    "temperature", "top_p", "max_tokens", "max_completion_tokens",
    "reasoning_effort", "response_format", "presence_penalty", "frequency_penalty",
)

KEYS_URL = "https://platform.openai.com/api-keys"
BILLING_URL = "https://platform.openai.com/settings/organization/billing"


class LLMError(RuntimeError):
    """An OpenAI problem with a user-facing message.

    ``kind`` is one of: config, auth, model, quota, rate_limit, network,
    permission, unknown. ``detail`` keeps the raw API message for logs.
    """

    def __init__(self, message: str, kind: str = "unknown", detail: str = ""):
        super().__init__(message)
        self.kind = kind
        self.detail = detail


# ---------------------------------------------------------------------------
# Settings + client
# ---------------------------------------------------------------------------

def model_for(purpose: str = "default") -> str:
    """Model ID for *purpose* ("default", "agent" or "fast")."""
    if purpose not in _PURPOSE_ENV:
        raise ValueError(f"unknown purpose {purpose!r}")
    if purpose != "default":
        specific = os.getenv(_PURPOSE_ENV[purpose], "").strip()
        if specific:
            return specific
    return os.getenv("OPENAI_MODEL", "").strip() or DEFAULT_MODEL


_client = None


def get_client():
    """Lazily created OpenAI client. Raises LLMError(kind="config") without a key."""
    global _client
    if _client is None:
        key = os.getenv("OPENAI_API_KEY", "").strip()
        if not key:
            raise LLMError(
                f"No OpenAI API key found. Create one at {KEYS_URL} and add "
                "OPENAI_API_KEY=... to the .env file in the repo root, then restart.",
                "config",
            )
        from openai import OpenAI

        _client = OpenAI(api_key=key)
    return _client


def reset_client() -> None:
    """Forget the cached client (e.g. after the key in .env changed)."""
    global _client
    _client = None


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

_MODEL_PROBLEM = ("does not exist", "not found", "deprecated", "shut down", "no longer",
                  "not supported", "do not have access", "does not have access", "retired")


def friendly_error(exc: BaseException, model: Optional[str] = None) -> LLMError:
    """Map an OpenAI SDK exception to an LLMError with an actionable message."""
    if isinstance(exc, LLMError):
        return exc
    import openai

    msg = str(getattr(exc, "message", "") or exc)
    low = msg.lower()
    code = str(getattr(exc, "code", "") or "")
    m = model or model_for()

    if isinstance(exc, openai.AuthenticationError):
        return LLMError(
            f"OpenAI rejected the API key (expired, revoked or mistyped). Create a new key at "
            f"{KEYS_URL}, put it in .env as OPENAI_API_KEY, then restart the app.",
            "auth", msg,
        )
    if code == "model_not_found" or (
        isinstance(exc, (openai.NotFoundError, openai.BadRequestError, openai.PermissionDeniedError))
        and "model" in low and any(w in low for w in _MODEL_PROBLEM)
    ):
        return LLMError(
            f"The model '{m}' isn't available (retired, misspelled, or your key has no access). "
            f"Set OPENAI_MODEL in .env, e.g. OPENAI_MODEL={DEFAULT_MODEL}.",
            "model", msg,
        )
    if isinstance(exc, openai.RateLimitError):
        if code == "insufficient_quota" or "quota" in low:
            return LLMError(
                f"Your OpenAI account has no credit left (insufficient quota). Add credit at {BILLING_URL}.",
                "quota", msg,
            )
        return LLMError("OpenAI is rate-limiting requests. Wait a moment and try again.", "rate_limit", msg)
    if isinstance(exc, openai.APIConnectionError):  # includes APITimeoutError
        return LLMError("Couldn't reach OpenAI. Check the internet connection and try again.", "network", msg)
    if isinstance(exc, openai.PermissionDeniedError):
        return LLMError(f"OpenAI refused the request (permission denied): {msg}", "permission", msg)
    return LLMError(f"OpenAI request failed: {msg}", "unknown", msg)


def _unsupported_param(exc: BaseException, kwargs: dict) -> Optional[str]:
    """Name of a droppable parameter the API rejected, if that's what *exc* is."""
    import openai

    if not isinstance(exc, openai.BadRequestError):
        return None
    param = getattr(exc, "param", None)
    if param in kwargs and param in _DROPPABLE:
        return param
    low = str(exc).lower()
    if any(w in low for w in ("unsupported", "not supported", "does not support", "unrecognized", "unknown parameter")):
        for p in _DROPPABLE:
            if p in kwargs and p in low:
                return p
    return None


# ---------------------------------------------------------------------------
# Calls
# ---------------------------------------------------------------------------

def create(*, purpose: str = "default", model: Optional[str] = None, **kwargs: Any):
    """``chat.completions.create`` with env-based model choice, automatic dropping
    of unsupported parameters, and friendly errors. Works with ``stream=True``."""
    model = model or model_for(purpose)
    client = get_client()
    kwargs = dict(kwargs)
    for _ in range(len(_DROPPABLE) + 1):
        try:
            return client.chat.completions.create(model=model, **kwargs)
        except Exception as exc:  # noqa: BLE001 - re-raised as LLMError below
            dropped = _unsupported_param(exc, kwargs)
            if dropped is None:
                raise friendly_error(exc, model) from exc
            kwargs.pop(dropped)
    raise LLMError(f"OpenAI kept rejecting the request parameters for '{model}'.", "unknown")


def complete(system: str, user: str, *, purpose: str = "default", json_mode: bool = False, **extra: Any) -> str:
    """One system + user turn; returns the reply text.

    ``json_mode`` requests a JSON object (falls back to prompt-only JSON if the
    model rejects ``response_format``); parse the result with :func:`parse_json`.
    """
    kwargs: dict[str, Any] = {
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        **extra,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    resp = create(purpose=purpose, **kwargs)
    return resp.choices[0].message.content or ""


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def parse_json(text: str) -> Any:
    """Parse model output as JSON, tolerating code fences and surrounding prose."""
    s = _FENCE.sub("", (text or "").strip()).strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        start, end = s.find("{"), s.rfind("}")
        if start != -1 and end > start:
            return json.loads(s[start:end + 1])
        raise


def available_models(prefix: str = "gpt-") -> list[str]:
    """Model IDs the current key can use (best effort; [] on any error)."""
    try:
        return sorted(m.id for m in get_client().models.list() if m.id.startswith(prefix))
    except Exception:  # noqa: BLE001 - purely informational
        return []


def check_connection(purpose: str = "default") -> dict:
    """Send a tiny request and report whether key + model work.

    Returns ``{"ok", "model", "message", "kind"}``; on a model problem the
    message lists the models this key can use.
    """
    model = model_for(purpose)
    try:
        reply = complete("Reply with the single word OK.", "ping", purpose=purpose)
        return {"ok": True, "model": model, "kind": "", "message": f"Connected: '{model}' replied {reply.strip()[:30]!r}."}
    except LLMError as e:
        message = str(e)
        if e.kind == "model":
            models = available_models()
            if models:
                message += " Models your key can use: " + ", ".join(models[:15]) + ("…" if len(models) > 15 else "")
        return {"ok": False, "model": model, "kind": e.kind, "message": message}
