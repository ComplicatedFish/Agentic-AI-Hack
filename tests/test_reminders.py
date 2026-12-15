from datetime import datetime, timedelta, timezone

import pytest

import seed as seeder
from app import actions, db, llm, reminders


@pytest.fixture(autouse=True)
def no_llm(monkeypatch):
    # The rule parser is what these tests pin down; keep Haiku out of it.
    monkeypatch.setattr(llm, "available", lambda: False)


REF = datetime(2026, 12, 15, 13, 40, tzinfo=reminders.TZ)


@pytest.mark.parametrize("text,expect", [
    ("remind mom in 5 minutes to drink water", REF + timedelta(minutes=5)),
    ("remind Ruth at 7pm to take her evening pills", REF.replace(hour=19, minute=0)),
    ("remind mom at 7:30 to call me", REF.replace(hour=19, minute=30)),
    ("remind mom tomorrow at 9am to call the pharmacy", (REF + timedelta(days=1)).replace(hour=9, minute=0)),
    ("remind mom at 10am", (REF + timedelta(days=1)).replace(hour=10, minute=0)),  # already past today
    ("remind mom tonight", REF.replace(hour=19, minute=0)),
    ("remind mom", REF + reminders.DEFAULT_DELAY),
])
def test_parse_time(text, expect):
    assert reminders.parse_time(text, REF) == expect


def test_rule_message():
    body = reminders._rule_message("remind mom at 7pm to take her evening pills")
    assert body == "Hi Ruth, a reminder from Maya: take your evening pills."


def test_approve_schedules_then_loop_sends():
    seeder.seed(with_memory=False)
    a = actions.draft("patient_reminder", request="remind mom in 30 minutes to take her evening pills")
    assert a["status"] == "pending" and a["send_at"] and "evening pills" in a["body"]
    done = actions.approve(a["id"], checked_numbers=False)
    assert done["delivery"]["status"] == "scheduled"
    row = db.one("SELECT * FROM scheduled_messages WHERE action_id=?", [a["id"]])
    assert row["status"] == "scheduled"
    sent_before = db.one("SELECT COUNT(*) n FROM messages WHERE direction='out'")["n"]

    assert reminders.run_due() == []  # not due yet
    later = datetime.now(timezone.utc) + timedelta(minutes=31)
    out = reminders.run_due(later)
    assert len(out) == 1 and out[0]["status"] in {"preview", "sent"}
    assert db.one("SELECT status FROM scheduled_messages WHERE id=?", [row["id"]])["status"] in {"preview", "sent"}
    assert db.one("SELECT COUNT(*) n FROM messages WHERE direction='out'")["n"] == sent_before + 1
    assert reminders.run_due(later) == []  # claimed once, never sent twice


def test_cancel():
    seeder.seed(with_memory=False)
    a = actions.draft("patient_reminder", request="remind mom in 2 hours to call me")
    actions.approve(a["id"], checked_numbers=False)
    row = db.one("SELECT * FROM scheduled_messages WHERE action_id=?", [a["id"]])
    assert reminders.cancel(row["id"]) and not reminders.cancel(row["id"])
    assert reminders.run_due(datetime.now(timezone.utc) + timedelta(hours=3)) == []
