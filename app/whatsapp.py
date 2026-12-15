"""WhatsApp through the Twilio Sandbox. The body is fixed text: no drug, doctor,
pharmacy or condition names on WhatsApp, ever."""
from __future__ import annotations

from typing import Any

from . import config, db

PATIENT_REMINDER_BODY = "Hi Ruth, Maya has a reminder for you."
FORBIDDEN = ["apixaban", "eliquis", "lee", "cardio", "pharmacy", "prior auth", "appeal", "summit", "blood", "mg", "pill", "refill"]


def assert_content_free(body: str) -> None:
    low = body.lower()
    bad = [w for w in FORBIDDEN if w in low]
    if bad:
        raise ValueError(f"WhatsApp body may not contain health details: {bad}")


def configured() -> bool:
    return bool(config.TWILIO_ACCOUNT_SID and config.TWILIO_AUTH_TOKEN and config.TWILIO_WHATSAPP_FROM and config.RUTH_WHATSAPP_TO)


def send_to_ruth(body: str = PATIENT_REMINDER_BODY) -> dict[str, Any]:
    assert_content_free(body)
    status, sid, error = "preview", None, None
    if configured():
        try:
            from twilio.rest import Client

            msg = Client(config.TWILIO_ACCOUNT_SID, config.TWILIO_AUTH_TOKEN).messages.create(
                from_="whatsapp:" + config.TWILIO_WHATSAPP_FROM,
                to="whatsapp:" + config.RUTH_WHATSAPP_TO,
                body=body,
            )
            status, sid = "sent", msg.sid
        except Exception as e:  # show the preview instead of failing the approval
            status, error = "failed", str(e)
    with db.tx() as c:
        c.execute("INSERT INTO messages (circle_id, direction, channel, counterpart, body, status, external_id, created_at)"
                  " VALUES (?,?,?,?,?,?,?,?)",
                  [config.CIRCLE_ID, "out", "whatsapp", "Ruth", body, status, sid, db.now()])
    return {"channel": "whatsapp", "to": "Ruth", "body": body, "status": status, "sid": sid, "error": error}


def record_reply(from_number: str, body: str, sid: str | None) -> dict[str, Any]:
    opted_out = body.strip().upper() in {"STOP", "UNSUBSCRIBE", "CANCEL"}
    with db.tx() as c:
        c.execute("INSERT INTO messages (circle_id, direction, channel, counterpart, body, status, external_id, created_at)"
                  " VALUES (?,?,?,?,?,?,?,?)",
                  [config.CIRCLE_ID, "in", "whatsapp", "Ruth", body[:500], "opted_out" if opted_out else "received", sid, db.now()])
    return {"opted_out": opted_out}


def thread() -> list[dict[str, Any]]:
    return db.rows("SELECT * FROM messages WHERE circle_id=? ORDER BY id", [config.CIRCLE_ID])
