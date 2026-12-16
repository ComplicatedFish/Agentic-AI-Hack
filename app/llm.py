"""One Anthropic client for the app. Absent credentials, callers use their deterministic path."""
from __future__ import annotations

import json
import logging
from typing import Any

from . import config

log = logging.getLogger("careloop.llm")
_client = None
MIN_TOKENS = 4000


def client():
    global _client
    if _client is None:
        import anthropic

        _client = anthropic.Anthropic()
    return _client


def available() -> bool:
    return config.anthropic_configured()


def json_call(model: str, system: str, user: str, schema: dict[str, Any], max_tokens: int = 2000) -> dict[str, Any] | None:
    """A single structured-output call. Returns None on any failure (caller falls back)."""
    if not available():
        return None
    import anthropic

    # The model may think before it answers; a small budget can go entirely on thinking and leave no JSON.
    max_tokens = max(max_tokens, MIN_TOKENS)
    try:
        resp = client().messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        )
        if resp.stop_reason == "refusal":
            return None
        text = next((b.text for b in resp.content if b.type == "text"), "")
        if not text:
            log.warning("json_call got no answer (stop_reason=%s, %s output tokens)", resp.stop_reason, resp.usage.output_tokens)
            return None
        return json.loads(text)
    except (anthropic.APIStatusError, anthropic.APIConnectionError, json.JSONDecodeError) as e:
        log.warning("json_call failed: %s", e)
        return None
