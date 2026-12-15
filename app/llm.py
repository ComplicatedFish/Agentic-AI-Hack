"""One Anthropic client for the app. Absent credentials, callers use their deterministic path."""
from __future__ import annotations

import json
import logging
from typing import Any

from . import config

log = logging.getLogger("careloop.llm")
_client = None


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
        return json.loads(text)
    except (anthropic.APIStatusError, anthropic.APIConnectionError, json.JSONDecodeError) as e:
        log.warning("json_call failed: %s", e)
        return None
