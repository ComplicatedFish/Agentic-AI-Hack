"""Daily WhatsApp reminders: draft, approve, send and queue the next, change, skip one, stop.
Runs on the rule parser (no Claude): clear wording only."""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import config, db, people, reminders
from app.main import app


@pytest.fixture()
def c(monkeypatch):
    monkeypatch.setattr(config, "DEMO_MODE", True)
    monkeypatch.setattr(reminders.llm, "json_call", lambda *a, **k: None)  # never call Claude here
    client = TestClient(app)
    client.post("/api/reset", json={"mode": "blank"})
    client.post("/api/people/changes", json={"ops": [{"op": "set_person", "patient": "John Doe", "owner": "Sam"}]})
    yield client
    people.flush()  # let memory updates finish before the next test re-seeds


def queued(schedule_id: int) -> list[dict]:
    return db.rows("SELECT * FROM scheduled_messages WHERE schedule_id=? AND status='scheduled'", [schedule_id])


def test_next_occurrence():
    tz = reminders.TZ
    at = datetime(2026, 12, 16, 10, 0, tzinfo=tz)
    assert reminders.next_occurrence(["09:00", "15:00"], at) == datetime(2026, 12, 16, 15, 0, tzinfo=tz)
    assert reminders.next_occurrence(["09:00", "15:00"], at.replace(hour=16)) == datetime(2026, 12, 17, 9, 0, tzinfo=tz)
    assert reminders.fmt_times(["15:00", "09:00"]) == "9:00 AM and 3:00 PM"


def test_daily_reminder_lifecycle(c):
    d = c.post("/api/actions", json={"kind": "patient_reminder",
                                     "request": "Remind John every day at 9am and 3pm to take his pills"}).json()
    assert d["schedule"] == {"times": ["09:00", "15:00"], "replaces": None}
    assert d["schedule_text"] == "Every day at 9:00 AM and 3:00 PM"
    assert d["title"].startswith("Daily WhatsApp reminder for John")
    assert d["body"] == "Hi John, a reminder from Sam: take your pills."
    assert not db.rows("SELECT * FROM schedules")  # nothing until approved

    ok = c.post(f"/api/actions/{d['id']}/approve", json={}).json()
    sid = ok["delivery"]["schedule_id"]
    assert ok["delivery"]["repeat"] == "Every day at 9:00 AM and 3:00 PM"
    [first] = queued(sid)

    # The loop sends it when due (a preview here: no Twilio in tests) and queues the next one.
    due = datetime.fromisoformat(first["send_at"]) + timedelta(seconds=1)
    sent = reminders.run_due(at=due)
    assert [s["id"] for s in sent] == [first["id"]]
    [nxt] = queued(sid)
    assert nxt["send_at"] > first["send_at"]

    # Skip one: the one after is queued instead.
    c.post(f"/api/scheduled/{nxt['id']}/cancel")
    [after] = queued(sid)
    assert after["send_at"] > nxt["send_at"]

    # Change the times by chat; approve; the old queued message is dropped.
    ch = c.post("/api/actions", json={"kind": "patient_reminder", "request": "Change John's daily reminder to 3pm and 9pm"}).json()
    assert ch["schedule"] == {"times": ["15:00", "21:00"], "replaces": sid}
    c.post(f"/api/actions/{ch['id']}/approve", json={})
    s = c.get("/api/schedules").json()
    assert [x["times"] for x in s] == [["15:00", "21:00"]] and s[0]["times_local"] == "3:00 PM and 9:00 PM"
    [q] = queued(sid)
    assert reminders.datetime.fromisoformat(q["send_at"]).astimezone(reminders.TZ).strftime("%H:%M") in ("15:00", "21:00")

    # Edit on the page (no draft), then stop it by chat.
    assert c.patch(f"/api/schedules/{sid}", json={"times": ["08:30"]}).json()["times"] == ["08:30"]
    assert c.patch(f"/api/schedules/{sid}", json={"times": ["25:00"]}).status_code == 422
    stop = c.post("/api/actions", json={"kind": "patient_reminder", "request": "Stop the daily reminder for John"}).json()
    assert stop["schedule"] == {"cancel": sid} and stop["schedule_text"] == "Stops the daily reminder"
    c.post(f"/api/actions/{stop['id']}/approve", json={})
    assert c.get("/api/schedules").json() == [] and queued(sid) == []


def test_unclear_daily_reminder_asks_first(c):
    r = c.post("/api/actions", json={"kind": "patient_reminder", "request": "Remind John every day to take his pills"}).json()
    assert "clarify" in r and "time" in r["clarify"]
    assert not db.rows("SELECT * FROM actions")


def test_route_without_claude_returns_nothing(c, monkeypatch):
    monkeypatch.setattr("app.router.llm.json_call", lambda *a, **k: None)
    assert c.post("/api/route", json={"text": "can u change john's daily whatshare reminer to 3pm"}).json() is None
