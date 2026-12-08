"""Thin wrapper around the Anthropic SDK used by the orchestrator and the specialists."""
from __future__ import annotations

import anthropic

from . import config

_client: anthropic.Anthropic | None = None
_fallbacks_ok = config.USE_FALLBACKS


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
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
