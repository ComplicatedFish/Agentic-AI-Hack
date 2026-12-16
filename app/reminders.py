"""Scheduled WhatsApp reminders: "remind Mom at 7pm to take her evening pills", and daily ones:
"remind Mom every day at 9am and 3pm to take her pills".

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
        "message": {"type": "string", "description": "The WhatsApp text the person receives, addressed to them, warm and short."},
        "send_at_local": {"type": "string", "description": "One-off: local send time, ISO 8601 without offset, e.g. 2026-12-15T19:00:00. "
                                                           "Daily: the first send."},
        "repeat_times": {"type": "array", "items": {"type": "string"},
                         "description": "Daily reminders: every local time of day as HH:MM (24h), e.g. [\"09:00\", \"15:00\"]. Empty for a one-off."},
        "change": {"type": "string", "enum": ["new", "change", "cancel"],
                   "description": "new reminder, change an existing daily one, or cancel (stop) an existing daily one"},
        "schedule_id": {"type": ["integer", "null"], "description": "The daily reminder being changed or cancelled"},
        "question": {"type": "string", "description": "A short question back when the request is unclear "
                                                      "(e.g. 9 morning or evening?). Empty when clear."},
    },
    "required": ["message", "send_at_local", "repeat_times", "change", "schedule_id", "question"],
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
    "If the time has already passed today, use tomorrow. "
    "'Every day', 'daily', 'twice a day', 'each morning' make a daily reminder: list each time in repeat_times. "
    "To change or stop an existing daily reminder, set change and schedule_id from the list below. "
    "Ask a short question only when a time can't be pinned down, e.g. 'twice a day' with one time given, or "
    "'at 9' for a daily reminder where morning or evening both fit. The question only asks: nothing is set or "
    "drafted until the user answers, so never say you set something. Use plain spelling (WhatsApp, reminder). "
    "If the request already includes your question and the user's answer, the answer settles it: read the times from "
    "the request and the answer together and don't ask again unless it is still impossible to work out.\n"
    f"Daily reminders now: {_schedules_line()}"
    )


def _schedules_line() -> str:
    rows = db.rows("SELECT id, body, times FROM schedules WHERE circle_id=? AND status='active'", [config.CIRCLE_ID])
    if not rows:
        return "none."
    return "; ".join(f"id {r['id']}: every day at {fmt_times(db.unj(r['times'], []))}: \"{r['body']}\"" for r in rows)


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


DAILY = re.compile(r"\b(every ?day|daily|each day|twice a day|three times a day|every (?:morning|evening|night))\b", re.I)
_TIME = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)", re.I)


def _rule_times(text: str) -> list[str]:
    """'at 9am and 3pm' -> ['09:00', '15:00']. Only times with am/pm count (the LLM handles the rest)."""
    out = []
    for h, m, ap in _TIME.findall(text):
        hour = int(h) % 12 + (12 if ap.lower().startswith("p") else 0)
        out.append(f"{hour:02d}:{int(m or 0):02d}")
    return sorted(set(out))


def _rule_plan(text: str) -> dict[str, Any]:
    """Daily / change / cancel without Claude: clear wording only."""
    active = db.rows("SELECT id FROM schedules WHERE circle_id=? AND status='active'", [config.CIRCLE_ID])
    only = active[0]["id"] if len(active) == 1 else None
    low = text.lower()
    if re.search(r"\b(stop|cancel|turn off|no more)\b", low) and only and re.search(r"daily|every|reminder", low):
        return {"change": "cancel", "schedule_id": only, "repeat_times": [], "question": ""}
    changing = bool(re.search(r"\b(change|move|switch|update|reschedule)\b", low)) and only is not None
    if DAILY.search(text) or changing:
        times = _rule_times(text)
        q = "" if times else "What time of day should it go out? For example 9am, or 9am and 9pm."
        return {"change": "change" if changing else "new", "schedule_id": only if changing else None, "repeat_times": times, "question": q}
    return {"change": "new", "schedule_id": None, "repeat_times": [], "question": ""}


def _valid_times(times: list[str]) -> list[str]:
    out = []
    for t in times or []:
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(t).strip())
        if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
            out.append(f"{int(m.group(1)):02d}:{m.group(2)}")
    return sorted(set(out))


def parse_request(text: str) -> dict[str, Any]:
    """-> {body, send_at (UTC ISO), send_at_local, engine, repeat_times, change, schedule_id, question}.
    repeat_times non-empty means a daily reminder; question means ask the user before drafting."""
    text = text.strip()[:600]
    ref = now()
    rule_when = parse_time(text, ref)
    body, when, engine = _rule_message(text), rule_when, "rules"
    plan = _rule_plan(text)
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
            active = {r["id"] for r in db.rows("SELECT id FROM schedules WHERE circle_id=? AND status='active'", [config.CIRCLE_ID])}
            sid = out.get("schedule_id") if out.get("schedule_id") in active else None
            change = out.get("change") if out.get("change") in ("new", "change", "cancel") else "new"
            if change != "new" and sid is None:  # nothing to change: treat it as a new one
                change = "new"
            plan = {"change": change, "schedule_id": sid, "repeat_times": _valid_times(out.get("repeat_times", [])),
                    "question": (out.get("question") or "").strip()}
        except (KeyError, ValueError) as e:
            log.warning("reminder parse fell back to rules: %s", e)
    body = whatsapp.clean(body)
    if plan["change"] == "cancel":
        row = db.one("SELECT body FROM schedules WHERE id=?", [plan["schedule_id"]])
        body = row["body"] if row else body
    if plan["repeat_times"] and not plan["question"]:
        first = next_occurrence(plan["repeat_times"], ref)
        when = first
    return {"body": body, "send_at": _to_utc_iso(when), "send_at_local": fmt_local(_to_utc_iso(when)), "engine": engine, **plan}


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
        return whatsapp.send(action["body"], whatsapp.patient_number(), to_label=whatsapp.patient_label())
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO scheduled_messages (circle_id, action_id, channel, to_label, to_number, body, send_at, status, created_at)"
            " VALUES (?,?,?,?,?,?,?, 'scheduled', ?)",
            [config.CIRCLE_ID, action["id"], "whatsapp", whatsapp.patient_label(), whatsapp.patient_number(), action["body"], send_at, db.now()],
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
        if row.get("schedule_id"):  # the next one comes after this one, never the same slot again
            queue_next(row["schedule_id"], after=datetime.fromisoformat(row["send_at"]).astimezone(TZ))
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
    """Cancel one message. For a daily reminder that skips just this one: the next is queued."""
    with db.tx() as c:
        ok = c.execute("UPDATE scheduled_messages SET status='cancelled' WHERE id=? AND status='scheduled'", [scheduled_id]).rowcount > 0
    row = db.one("SELECT schedule_id, send_at FROM scheduled_messages WHERE id=?", [scheduled_id])
    if ok and row and row["schedule_id"]:
        queue_next(row["schedule_id"], after=datetime.fromisoformat(row["send_at"]).astimezone(TZ))
    return ok


# ---------------------------------------------------------------- daily reminders
def fmt_times(times: list[str]) -> str:
    """['09:00', '15:00'] -> '9:00 AM and 3:00 PM'."""
    shown = [datetime.strptime(t, "%H:%M").strftime("%-I:%M %p") for t in sorted(times)]
    return shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " and " + shown[-1]


def next_occurrence(times: list[str], after: datetime) -> datetime:
    """The first of the daily times strictly after `after` (local)."""
    after = after.astimezone(TZ)
    for day in range(0, 2):
        base = (after + timedelta(days=day)).date()
        for t in sorted(times):
            h, m = map(int, t.split(":"))
            at = datetime(base.year, base.month, base.day, h, m, tzinfo=TZ)
            if at > after:
                return at
    raise ValueError("no times")


def queue_next(schedule_id: int, after: datetime | None = None) -> str | None:
    """Keep exactly one upcoming message queued for an active daily reminder."""
    s = db.one("SELECT * FROM schedules WHERE id=?", [schedule_id])
    if not s or s["status"] != "active":
        return None
    if db.one("SELECT id FROM scheduled_messages WHERE schedule_id=? AND status='scheduled'", [schedule_id]):
        return s["next_at"]
    times = db.unj(s["times"], [])
    if not times:
        return None
    send_at = _to_utc_iso(next_occurrence(times, max(after or now(), now())))
    with db.tx() as c:
        c.execute("INSERT INTO scheduled_messages (circle_id, action_id, channel, to_label, to_number, body, send_at, status, "
                  "schedule_id, created_at) VALUES (?,?,?,?,?,?,?, 'scheduled', ?, ?)",
                  [config.CIRCLE_ID, s["action_id"], "whatsapp", whatsapp.patient_label(), whatsapp.patient_number(),
                   s["body"], send_at, schedule_id, db.now()])
        c.execute("UPDATE schedules SET next_at=? WHERE id=?", [send_at, schedule_id])
    return send_at


def _drop_queued(schedule_id: int) -> None:
    with db.tx() as c:
        c.execute("UPDATE scheduled_messages SET status='cancelled' WHERE schedule_id=? AND status='scheduled'", [schedule_id])


def create_schedule(action_id: int, body: str, times: list[str]) -> dict[str, Any]:
    with db.tx() as c:
        cur = c.execute("INSERT INTO schedules (circle_id, action_id, body, times, status, created_at, updated_at) VALUES (?,?,?,?, 'active', ?, ?)",
                        [config.CIRCLE_ID, action_id, body, db.j(sorted(times)), db.now(), db.now()])
        sid = cur.lastrowid
    queue_next(sid)
    return get_schedule(sid)


def update_schedule(schedule_id: int, times: list[str] | None = None, body: str | None = None) -> dict[str, Any]:
    s = db.one("SELECT * FROM schedules WHERE id=? AND status='active'", [schedule_id])
    if not s:
        raise KeyError(schedule_id)
    times = _valid_times(times) if times is not None else db.unj(s["times"], [])
    if not times:
        raise ValueError("A daily reminder needs at least one time, like 09:00.")
    with db.tx() as c:
        c.execute("UPDATE schedules SET times=?, body=?, updated_at=? WHERE id=?",
                  [db.j(times), whatsapp.clean(body) if body else s["body"], db.now(), schedule_id])
    _drop_queued(schedule_id)
    queue_next(schedule_id)
    return get_schedule(schedule_id)


def cancel_schedule(schedule_id: int) -> bool:
    with db.tx() as c:
        n = c.execute("UPDATE schedules SET status='cancelled', next_at=NULL, updated_at=? WHERE id=? AND status='active'",
                      [db.now(), schedule_id]).rowcount
    _drop_queued(schedule_id)
    return n > 0


def get_schedule(schedule_id: int) -> dict[str, Any]:
    s = db.one("SELECT * FROM schedules WHERE id=?", [schedule_id])
    s["times"] = db.unj(s["times"], [])
    s["times_local"] = fmt_times(s["times"]) if s["times"] else ""
    s["next_local"] = fmt_local(s["next_at"])
    return s


def list_schedules() -> list[dict[str, Any]]:
    return [get_schedule(r["id"]) for r in db.rows("SELECT id FROM schedules WHERE circle_id=? AND status='active' ORDER BY id", [config.CIRCLE_ID])]


def list_scheduled() -> list[dict[str, Any]]:
    rs = db.rows("SELECT * FROM scheduled_messages WHERE circle_id=? ORDER BY send_at DESC LIMIT 50", [config.CIRCLE_ID])
    for r in rs:
        r["send_at_local"] = fmt_local(r["send_at"])
    return rs


def run_due_everyone() -> list[dict[str, Any]]:
    """Every person's due messages: each person's reminders live in their own record."""
    from . import persons

    done = []
    for pid in persons.ids():
        with persons.using(pid):
            done += run_due()
    return done


async def loop(every: float = 10.0) -> None:
    while True:
        try:
            await asyncio.to_thread(run_due_everyone)
        except Exception as e:  # keep the loop alive
            log.warning("reminder loop: %s", e)
        await asyncio.sleep(every)
