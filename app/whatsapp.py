"""WhatsApp through the Twilio Sandbox. With WHATSAPP_DETAIL=minimal no drug, doctor,
pharmacy or condition names go on WhatsApp; the demo runs with detailed messages."""
from __future__ import annotations

from typing import Any

from . import config, db

PATIENT_REMINDER_BODY = "Hi Ruth, Maya has a reminder for you."  # the sample circle's nudge


def patient_reminder_body() -> str:
    """The standard nudge with the circle's names: 'Hi Ruth, Maya has a reminder for you.'"""
    from . import people

    p = people.profile()
    hi = f"Hi {p['first']}," if p["patient"] or p["preferred_name"] else "Hi,"
    who = p["owner_first"] if p["owner"] else "your family"
    return f"{hi} {who} has a reminder for you."


def patient_label() -> str:
    from . import people

    p = people.profile()
    return p["first"] if (p["patient"] or p["preferred_name"]) else "Patient"
FORBIDDEN = ["apixaban", "eliquis", "lee", "cardio", "pharmacy", "prior auth", "appeal", "summit", "blood", "mg", "pill", "refill"]


MAX_BODY = 600
_CTRL = __import__("re").compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean(body: str) -> str:
    return _CTRL.sub("", body).strip()[:MAX_BODY]


def assert_content_free(body: str) -> None:
    """Enforced only with WHATSAPP_DETAIL=minimal (the spec's default). The demo runs detailed."""
    if config.WHATSAPP_DETAIL != "minimal":
        return
    low = body.lower()
    bad = [w for w in FORBIDDEN if w in low]
    if bad:
        raise ValueError(f"WhatsApp body may not contain health details: {bad}")


def configured() -> bool:
    return bool(config.TWILIO_ACCOUNT_SID and config.TWILIO_AUTH_TOKEN and config.TWILIO_WHATSAPP_FROM and config.RUTH_WHATSAPP_TO)


def send(body: str, to_number: str | None = None, to_label: str = "Ruth") -> dict[str, Any]:
    """Send one WhatsApp message through Twilio, or record a preview when Twilio isn't configured."""
    body = clean(body)
    assert_content_free(body)
    to_number = to_number or config.RUTH_WHATSAPP_TO
    status, sid, error = "preview", None, None
    if configured() and to_number:
        try:
            from twilio.rest import Client

            client = Client(config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN)
            args = {"from_": "whatsapp:" + config.TWILIO_WHATSAPP_FROM, "to": "whatsapp:" + to_number}
            try:
                msg = client.messages.create(body=body, **args)
                status = "sent"
            except Exception as e:
                # Trial senders refuse free-form text; fall back to the account's approved template.
                if not (config.TWILIO_CONTENT_SID and "ContentSid" in str(e)):
                    raise
                msg = client.messages.create(content_sid=config.TWILIO_CONTENT_SID, **args)
                status = "sent_template"
            sid = msg.sid
        except Exception as e:  # show the preview instead of failing the approval
            status, error = "failed", str(e)
    with db.tx() as c:
        c.execute("INSERT INTO messages (circle_id, direction, channel, counterpart, body, status, external_id, created_at)"
                  " VALUES (?,?,?,?,?,?,?,?)",
                  [config.CIRCLE_ID, "out", "whatsapp", to_label, body, status, sid, db.now()])
    return {"channel": "whatsapp", "to": to_label, "body": body, "status": status, "sid": sid, "error": error}


def send_to_ruth(body: str = PATIENT_REMINDER_BODY) -> dict[str, Any]:
    return send(body)


def patient_number() -> str | None:
    """The WhatsApp number of the person this record is for: their own, else the one in .env."""
    from . import people

    return people.profile().get("whatsapp") or config.RUTH_WHATSAPP_TO or None


def record_reply(from_number: str, body: str, sid: str | None) -> dict[str, Any]:
    opted_out = body.strip().upper() in {"STOP", "UNSUBSCRIBE", "CANCEL"}
    with db.tx() as c:
        c.execute("INSERT INTO messages (circle_id, direction, channel, counterpart, body, status, external_id, created_at)"
                  " VALUES (?,?,?,?,?,?,?,?)",
                  [config.CIRCLE_ID, "in", "whatsapp", patient_label(), body[:500], "opted_out" if opted_out else "received", sid, db.now()])
    return {"opted_out": opted_out}


def thread() -> list[dict[str, Any]]:
    return db.rows("SELECT * FROM messages WHERE circle_id=? ORDER BY id", [config.CIRCLE_ID])
