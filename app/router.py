"""Where a chat message goes. Clear cases are routed in the browser; this handles the rest with
claude-haiku-5-5, so typos ("reminer", "whatshare") and polite forms ("can you change...") still land
in the right flow. Without Claude it returns nothing and the browser's keyword routing stands."""
from __future__ import annotations

from typing import Any

from . import config, db, llm, people

INTENTS = ["question", "update", "reminder", "call", "refax"]

SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": INTENTS},
        "contact": {"type": "string", "description": "call: who the user spoke to, e.g. \"CVS pharmacy\". Otherwise \"\"."},
    },
    "required": ["intent", "contact"],
    "additionalProperties": False,
}


def system_prompt() -> str:
    p = people.profile()
    daily = db.one("SELECT COUNT(*) AS n FROM schedules WHERE circle_id=? AND status='active'", [config.CIRCLE_ID])["n"]
    return f"""You route messages a caregiver types into CareLoop, an app that tracks medicine logistics for {people.who_line()}.
The caregiver is {p['owner'] or 'the user'}. Messages may have typos; read them for what they mean.

Pick one intent:
- reminder: send, schedule, change, move or stop a WhatsApp reminder or message to the person cared for, once or every day
  (e.g. "can u change john's daily whatshare reminer to 3pm", "text mom at 7 to take her pills", "stop the daily reminder").
  There {'is' if daily == 1 else 'are'} {daily} daily reminder{'' if daily == 1 else 's'} set up now.
- update: the user tells CareLoop a fact to record or change: a new medicine, a refill, a dose, a condition, a phone or fax
  number, a date of birth, an appointment, a promise someone made, or something to note.
- call: the user reports a phone call they had ("I called the pharmacy, they said...", "spoke with Dr. Patel's office").
- refax: the user asks to draft the re-fax request or letter.
- question: anything the user asks or wants to know, greetings, and anything else."""


def route(text: str) -> dict[str, Any] | None:
    out = llm.json_call(config.FAST_MODEL, system_prompt(), f"Message: {text.strip()[:1000]}", SCHEMA, max_tokens=200)
    if not out or out.get("intent") not in INTENTS:
        return None
    return {"intent": out["intent"], "contact": (out.get("contact") or "").strip()[:80], "engine": config.FAST_MODEL}
