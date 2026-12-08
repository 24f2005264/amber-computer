"""Thin wrapper around the Anthropic SDK used by the orchestrator and the specialists."""
from __future__ import annotations

import os

import anthropic

from . import config

_client: anthropic.Anthropic | None = None
_api_key: str | None = None  # set from the UI for this session; never written to disk
_fallbacks_ok = config.USE_FALLBACKS


class MissingAPIKey(Exception):
    pass


def set_api_key(key: str | None):
    """Use a key entered in the UI. Empty means fall back to the environment/.env."""
    global _api_key, _client
    key = (key or "").strip() or None
    if key != _api_key:
        _api_key, _client = key, None


def has_api_key() -> bool:
    env = os.getenv("ANTHROPIC_API_KEY", "").strip()
    return bool(_api_key or (env and not env.endswith("...")))


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        if not has_api_key():
            raise MissingAPIKey("No Anthropic API key. Paste one in the sidebar (or set ANTHROPIC_API_KEY in .env).")
        _client = anthropic.Anthropic(api_key=_api_key) if _api_key else anthropic.Anthropic()
    return _client


def create(**kwargs):
    """messages.create with server-side refusal fallbacks when available."""
    global _fallbacks_ok
    kwargs.setdefault("model", config.MODEL)
    kwargs.setdefault("thinking", {"type": "adaptive"})
    if _fallbacks_ok:
        try:
            return client().beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        except (TypeError, anthropic.BadRequestError) as e:
            if isinstance(e, anthropic.BadRequestError) and "fallback" not in str(e).lower():
                raise
            _fallbacks_ok = False  # SDK/account without the beta: use the standard endpoint
    return client().messages.create(**kwargs)


def dump_content(content) -> list[dict]:
    """Serialize response content blocks for storage; replayed unchanged on the next turn."""
    out = []
    for b in content:
        d = b.model_dump(mode="json", exclude_none=True) if hasattr(b, "model_dump") else dict(b)
        out.append(d)
    return out
