"""Scheduled WhatsApp reminders: "remind Mom at 7pm to take her evening pills".

The chat (typed or spoken) drafts a patient_reminder with a body and a send time. Nothing is
scheduled until Maya approves it. A background loop sends due messages. Times use the real
clock in Ruth's timezone, not CARELOOP_TODAY.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from . import config, db, llm, whatsapp

log = logging.getLogger("careloop.reminders")

TZ = ZoneInfo(config.CARELOOP_TZ)
DEFAULT_DELAY = timedelta(minutes=2)

SCHEMA = {
    "type": "object",
    "properties": {
        "message": {"type": "string", "description": "The WhatsApp text Ruth receives, addressed to her, warm and short."},
        "send_at_local": {"type": "string", "description": "Local send time, ISO 8601 without offset, e.g. 2026-12-15T19:00:00."},
    },
    "required": ["message", "send_at_local"],
    "additionalProperties": False,
}

def system_prompt() -> str:
    from . import people

    p = people.profile()
    first, owner = p["first"], p["owner_first"] if p["owner"] else "their family"
    rel = f"their {p['owner_relation']} " if p["owner_relation"] else ""
    return (
    f"You turn a caregiver's request into one WhatsApp reminder for {people.who_line()}, sent by CareLoop "
    f"on behalf of {rel}{owner}. Write the message to {first} in plain, kind words, under 160 characters, "
    f"starting 'Hi {first},'. Include what to do, and say it's from {owner}. Never add medical advice, doses or "
    "instructions that the request didn't contain. Work out the send time from the request and the current "
    "local time. If no time is given, use 2 minutes from now. 'Tonight' with no hour means 7 PM. "
    "If the time has already passed today, use tomorrow."
    )


def now() -> datetime:
    return datetime.now(TZ)


def _to_utc_iso(local: datetime) -> str:
    if local.tzinfo is None:
        local = local.replace(tzinfo=TZ)
    return local.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_time(text: str, ref: datetime | None = None) -> datetime:
    """Rule parser for the times people say: in 5 minutes, at 7pm, at 7:30, tonight, tomorrow at 9am."""
    ref = ref or now()
    t = text.lower()
    m = re.search(r"\bin (\d{1,3}|a|an|one|two|five|ten|fifteen|thirty) ?(sec|second|min|minute|hour|hr)s?\b", t)
    if m:
        words = {"a": 1, "an": 1, "one": 1, "two": 2, "five": 5, "ten": 10, "fifteen": 15, "thirty": 30}
        n = int(m.group(1)) if m.group(1).isdigit() else words[m.group(1)]
        unit = m.group(2)
        delta = timedelta(seconds=n) if unit.startswith("sec") else timedelta(hours=n) if unit.startswith("h") else timedelta(minutes=n)
        return ref + delta
    day = ref + timedelta(days=1) if "tomorrow" in t else ref
    m = re.search(r"\b(?:at|by|around)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?", t) or \
        re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)", t)
    if m:
        hour, minute, ampm = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").replace(".", "")
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        elif not ampm and hour < 8:  # "at 7" in a care context means evening
            hour += 12
        if hour > 23 or minute > 59:
            return ref + DEFAULT_DELAY
        when = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
    elif "tonight" in t or "this evening" in t:
        when = day.replace(hour=19, minute=0, second=0, microsecond=0)
    elif "morning" in t:
        when = day.replace(hour=9, minute=0, second=0, microsecond=0)
    else:
        return ref + DEFAULT_DELAY
    if when <= ref and "tomorrow" not in t:
        when += timedelta(days=1)
    return when


def _rule_message(text: str) -> str:
    """'remind mom at 7pm to take her evening pills' -> 'Hi Ruth, a reminder from Maya: take your evening pills.'"""
    m = re.search(r"\bto (.+)$", text.strip(), re.I)
    what = m.group(1) if m else ""
    what = re.sub(r"\b(?:at|in|by|around)\s+\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?\b|\bin \d+ ?\w+\b|\b(tonight|tomorrow( morning)?|this evening)\b", "", what, flags=re.I)
    what = re.sub(r"\b(her|his)\b", "your", what, flags=re.I)
    what = re.sub(r"\b(she|he)\b", "you", what, flags=re.I)
    what = re.sub(r"\s+", " ", what).strip(" .,")
    if not what:
        return whatsapp.patient_reminder_body()
    from . import people

    p = people.profile()
    hi = f"Hi {p['first']}," if p["patient"] or p["preferred_name"] else "Hi,"
    return f"{hi} a reminder from {p['owner_first'] if p['owner'] else 'your family'}: {what}."


def parse_request(text: str) -> dict[str, Any]:
    """-> {body, send_at (UTC ISO), send_at_local (display), engine}"""
    text = text.strip()[:300]
    ref = now()
    rule_when = parse_time(text, ref)
    body, when, engine = _rule_message(text), rule_when, "rules"
    out = llm.json_call(config.FAST_MODEL, system_prompt(),
                        f"Current local time: {ref.strftime('%A %Y-%m-%dT%H:%M')} ({config.CARELOOP_TZ}).\nRequest: {text}",
                        SCHEMA, max_tokens=400)
    if out:
        try:
            llm_when = datetime.fromisoformat(out["send_at_local"]).replace(tzinfo=TZ)
            # Trust the LLM's wording; trust its time only when it's sane (future, within 8 days).
            if ref - timedelta(minutes=1) <= llm_when <= ref + timedelta(days=8):
                when = llm_when
            body, engine = out["message"].strip() or body, "haiku"
        except (KeyError, ValueError) as e:
            log.warning("reminder parse fell back to rules: %s", e)
    body = whatsapp.clean(body)
    return {"body": body, "send_at": _to_utc_iso(when), "send_at_local": fmt_local(_to_utc_iso(when)), "engine": engine}


def fmt_local(utc_iso: str | None) -> str:
    if not utc_iso:
        return ""
    t = datetime.fromisoformat(utc_iso).astimezone(TZ)
    today = now().date()
    day = "today" if t.date() == today else "tomorrow" if t.date() == today + timedelta(days=1) else t.strftime("%a %b %-d")
    return f"{t.strftime('%-I:%M %p')} {day}"


def schedule(action: dict[str, Any]) -> dict[str, Any]:
    """Called on approve. Future send_at -> a scheduled row; otherwise send now."""
    send_at = action.get("send_at")
    if not send_at or datetime.fromisoformat(send_at) <= datetime.now(timezone.utc) + timedelta(seconds=5):
        return whatsapp.send(action["body"], to_label=whatsapp.patient_label())
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO scheduled_messages (circle_id, action_id, channel, to_label, to_number, body, send_at, status, created_at)"
            " VALUES (?,?,?,?,?,?,?, 'scheduled', ?)",
            [config.CIRCLE_ID, action["id"], "whatsapp", whatsapp.patient_label(), config.RUTH_WHATSAPP_TO or None, action["body"], send_at, db.now()],
        )
        sid = cur.lastrowid
    return {"channel": "whatsapp", "to": whatsapp.patient_label(), "body": action["body"], "status": "scheduled",
            "scheduled_id": sid, "send_at": send_at, "send_at_local": fmt_local(send_at)}


def run_due(at: datetime | None = None) -> list[dict[str, Any]]:
    """Send every scheduled message that is due. Each row is claimed once, so two loops never double-send."""
    at = (at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
    due = db.rows("SELECT id FROM scheduled_messages WHERE status='scheduled' AND send_at <= ? ORDER BY send_at", [at])
    done = []
    for r in due:
        with db.tx() as c:
            claimed = c.execute("UPDATE scheduled_messages SET status='sending' WHERE id=? AND status='scheduled'", [r["id"]]).rowcount
        if not claimed:
            continue
        row = db.one("SELECT * FROM scheduled_messages WHERE id=?", [r["id"]])
        try:
            res = whatsapp.send(row["body"], row["to_number"], row["to_label"])
        except Exception as e:  # never leave a row stuck in 'sending'
            res = {"status": "failed", "sid": None, "error": str(e)}
        status = res["status"] if res["status"] in ("sent", "sent_template", "preview") else "failed"
        with db.tx() as c:
            c.execute("UPDATE scheduled_messages SET status=?, sid=?, error=?, sent_at=? WHERE id=?",
                      [status, res.get("sid"), res.get("error"), db.now(), r["id"]])
        log.info("scheduled message %s -> %s", r["id"], res["status"])
        done.append({"id": r["id"], **res})
    return done


def send_now(scheduled_id: int) -> bool:
    """Move a scheduled reminder's time to now; the next loop pass (or this call) sends it."""
    with db.tx() as c:
        n = c.execute("UPDATE scheduled_messages SET send_at=? WHERE id=? AND status='scheduled'",
                      [datetime.now(timezone.utc).isoformat(timespec="seconds"), scheduled_id]).rowcount
    if n:
        run_due()
    return n > 0


def cancel(scheduled_id: int) -> bool:
    with db.tx() as c:
        return c.execute("UPDATE scheduled_messages SET status='cancelled' WHERE id=? AND status='scheduled'", [scheduled_id]).rowcount > 0


def list_scheduled() -> list[dict[str, Any]]:
    rs = db.rows("SELECT * FROM scheduled_messages WHERE circle_id=? ORDER BY send_at DESC LIMIT 50", [config.CIRCLE_ID])
    for r in rs:
        r["send_at_local"] = fmt_local(r["send_at"])
    return rs


async def loop(every: float = 10.0) -> None:
    while True:
        try:
            await asyncio.to_thread(run_due)
        except Exception as e:  # keep the loop alive
            log.warning("reminder loop: %s", e)
        await asyncio.sleep(every)
