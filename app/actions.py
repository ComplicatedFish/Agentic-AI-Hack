"""Drafts and the approve gate. The agent can only draft; only approve() does anything
outside the app. Approval is required because an earlier auto-send version used the
stale fax number (see the commit history and the Entire checkpoint)."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fpdf import FPDF

from . import config, db, facts, reminders, rules, whatsapp

APPEALS = "org:summit-blue:partd-cd-appeals"
KINDS = {"refax_request", "patient_reminder"}


class GateError(Exception):
    """Approve refused: a number in the draft is part of an open conflict and wasn't checked."""

    def __init__(self, numbers: list[str]):
        super().__init__("Check these numbers first: " + ", ".join(facts.pretty_phone(n) for n in numbers))
        self.numbers = numbers


def _letter_fax() -> dict[str, Any] | None:
    """The appeals fax from Summit Blue's own letter (document), not from a phone call."""
    fs = facts.current(subject=APPEALS, predicate="fax_number")
    docs = [f for f in fs if f["origin"] in ("document", "user_asserted")]
    return (docs or fs or [None])[-1]


def _appeal_due() -> str | None:
    a = db.one("SELECT deadline FROM appeals WHERE status='not_filed' ORDER BY deadline")
    return a["deadline"] if a else None


def _row(action_id: int) -> dict[str, Any]:
    a = db.one("SELECT * FROM actions WHERE id=?", [action_id])
    if not a:
        raise KeyError(action_id)
    return a


def present(a: dict[str, Any]) -> dict[str, Any]:
    a = dict(a)
    a["numbers"] = db.unj(a.get("numbers"), [])
    a["evidence"] = db.unj(a.get("evidence"), [])
    a["files"] = db.unj(a.get("files"), [])
    a["delivery"] = db.unj(a.get("delivery"), None)
    a["send_at_local"] = reminders.fmt_local(a.get("send_at"))
    a["schedule"] = db.unj(a.get("schedule"), None)
    sch = a["schedule"]
    a["schedule_text"] = ("Stops the daily reminder" if sch.get("cancel") else
                          f"Every day at {reminders.fmt_times(sch['times'])}") if sch else ""
    in_conflict = facts.numbers_in_conflict()
    a["numbers_view"] = [
        {"value": n, "pretty": facts.pretty_phone(n), "in_conflict": n in in_conflict,
         "source": next((f["source_label"] for f in facts.current() if f["value"] == n), None)}
        for n in a["numbers"]
    ]
    a["needs_check"] = a["status"] == "pending" and any(n["in_conflict"] for n in a["numbers_view"])
    return a


def list_actions(status: str | None = None) -> list[dict[str, Any]]:
    if status:
        rs = db.rows("SELECT * FROM actions WHERE circle_id=? AND status=? ORDER BY id DESC", [config.CIRCLE_ID, status])
    else:
        rs = db.rows("SELECT * FROM actions WHERE circle_id=? ORDER BY id DESC", [config.CIRCLE_ID])
    return [present(r) for r in rs]


def draft(kind: str, open_item_id: int | None = None, request: str | None = None) -> dict[str, Any]:
    if kind not in KINDS:
        raise ValueError(f"unknown action kind {kind}")
    request = (request or "").strip()
    existing = None if request else db.one("SELECT * FROM actions WHERE circle_id=? AND kind=? AND status='pending' AND send_at IS NULL",
                                           [config.CIRCLE_ID, kind])
    if existing:  # one pending plain draft per kind; drafting again returns it
        return present(existing)
    send_at = None
    schedule: dict[str, Any] | None = None
    if kind == "refax_request":
        lee = db.one("SELECT * FROM contacts WHERE id='ct_lee'")
        if not lee or not facts.current(subject=APPEALS, predicate="fax_number"):
            raise ValueError("The re-fax letter is written for the sample data (Dr. Lee and Summit Blue). "
                             "Load the sample data to try it.")
        fax = _letter_fax()
        due = _appeal_due()
        due_txt = rules.fmt(date.fromisoformat(due)) if due else "the appeal deadline"
        sent = facts.current(subject=APPEALS, predicate="pa_submitted_to_fax")
        prior = f" The Dec 1 fax went to {facts.pretty_phone(sent[0]['value'])}." if sent and sent[0]["value"] != fax["value"] else ""
        body = (
            f"Hello, this is Maya Alvarez, Ruth Alvarez's daughter. Please re-send the prior authorization request "
            f"for apixaban 5 mg for Ruth Alvarez to Summit Blue Part D Coverage Determinations and Appeals at "
            f"{facts.pretty_phone(fax['value'])}, the number on their Dec 3 letter (page 2).{prior} "
            f"The appeal must reach Summit Blue by {due_txt}. Reference A-4471. Thank you."
        )
        numbers = [lee["fax"], fax["value"]] + ([sent[0]["value"]] if prior else [])
        row = {
            "title": "Ask Dr. Lee's office to re-fax the prior auth",
            "recipient": lee["name"],
            "recipient_number": lee["fax"],
            "body": body,
            "numbers": numbers,
            "evidence": [fax["id"]] + [s["id"] for s in sent],
        }
    else:
        parsed = reminders.parse_request(request) if request else None
        if parsed and parsed["question"]:
            return {"clarify": parsed["question"], "request": request}  # nothing drafted until it's clear
        send_at = parsed["send_at"] if parsed else None
        who = whatsapp.patient_label()
        if parsed and parsed["change"] == "cancel":
            schedule = {"cancel": parsed["schedule_id"]}
        elif parsed and parsed["repeat_times"]:
            schedule = {"times": parsed["repeat_times"], "replaces": parsed["schedule_id"] if parsed["change"] == "change" else None}
        if schedule:
            send_at = None
            times_txt = reminders.fmt_times(schedule["times"]) if schedule.get("times") else ""
            title = (f"Stop the daily WhatsApp reminder for {who}" if schedule.get("cancel") else
                     f"{'Change the daily' if schedule.get('replaces') else 'Daily'} WhatsApp reminder for {who}: {times_txt}")
        row = {
            "title": title if schedule else (f"WhatsApp reminder for {who}, {parsed['send_at_local']}" if parsed
                                             else f"WhatsApp reminder for {who}"),
            "recipient": f"{whatsapp.patient_label()} (WhatsApp)",
            "recipient_number": config.RUTH_WHATSAPP_TO or None,
            "body": parsed["body"] if parsed else whatsapp.patient_reminder_body(),
            "numbers": [],
            "evidence": [request] if request else [],
        }
        whatsapp.assert_content_free(row["body"])
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO actions (circle_id, kind, open_item_id, title, recipient, recipient_number, body, numbers, evidence, status,"
            " send_at, schedule, created_at) VALUES (?,?,?,?,?,?,?,?,?, 'pending', ?, ?, ?)",
            [config.CIRCLE_ID, kind, open_item_id, row["title"], row["recipient"], row["recipient_number"], row["body"],
             db.j(row["numbers"]), db.j(row["evidence"]), send_at, db.j(schedule) if kind == "patient_reminder" and schedule else None,
             db.now()],
        )
        new_id = cur.lastrowid
    return present(_row(new_id))


def _pdf(a: dict[str, Any]) -> str:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, "Fax request", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=11)
    pdf.cell(0, 8, f"To: {a['recipient']} (fax {facts.pretty_phone(a['recipient_number'])})", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 8, f"From: Maya Alvarez, on behalf of Ruth Alvarez. Date: {rules.fmt(config.TODAY)}, {config.TODAY.year}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.multi_cell(0, 6, a["body"])
    pdf.ln(6)
    pdf.set_font("Helvetica", "I", 9)
    pdf.multi_cell(0, 5, "Prepared by CareLoop and approved by Maya. Logistics only, not medical advice.")
    name = f"refax_{a['id']}.pdf"
    config.OUT_DIR.mkdir(exist_ok=True)
    pdf.output(str(config.OUT_DIR / name))
    return name


def _ics(a: dict[str, Any], when: date, summary: str) -> str:
    stamp = db.now().replace("-", "").replace(":", "").split("+")[0] + "Z"
    day = when.strftime("%Y%m%d")
    text = "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//CareLoop//EN", "BEGIN:VEVENT",
        f"UID:careloop-action-{a['id']}@careloop", f"DTSTAMP:{stamp}",
        f"DTSTART:{day}T170000Z", f"DTEND:{day}T173000Z", f"SUMMARY:{summary}",
        "DESCRIPTION:Created by CareLoop when Maya approved the re-fax request. Ref A-4471.",
        "END:VEVENT", "END:VCALENDAR", "",
    ])
    name = f"followup_{a['id']}.ics"
    (config.OUT_DIR / name).write_text(text)
    return name


def approve(action_id: int, checked_numbers: bool, by: str = "Maya") -> dict[str, Any]:
    a = _row(action_id)
    if a["status"] != "pending":
        raise ValueError(f"action {action_id} is {a['status']}")
    in_conflict = sorted(set(db.unj(a["numbers"], [])) & facts.numbers_in_conflict())
    if in_conflict and not checked_numbers:
        raise GateError(in_conflict)
    files: list[str] = []
    delivery: dict[str, Any] | None = None
    if a["kind"] == "refax_request":
        due = _appeal_due()
        follow = date.fromisoformat(due) if due else config.TODAY + timedelta(days=2)
        files.append(_pdf(a))
        summary = f"Call Dr. Lee's office if no confirmation by {rules.fmt(follow)}"
        files.append(_ics(a, follow, summary))
        with db.tx() as c:
            c.execute("INSERT OR REPLACE INTO promises (id, circle_id, made_by, what, due, ref, status, links, source, created_at)"
                      " VALUES (?,?,?,?,?,?, 'open', ?,?,?)",
                      [f"pr_action_{a['id']}", config.CIRCLE_ID, "Dr. Lee's office", "re-fax the prior auth to Summit Blue",
                       follow.isoformat(), "A-4471", db.j(["pa_1"]), f"action {a['id']}", db.now()])
            c.execute("INSERT INTO reminders (circle_id, text, due, who, source, file, created_at) VALUES (?,?,?,?,?,?,?)",
                      [config.CIRCLE_ID, summary + ", ref A-4471", follow.isoformat() + "T09:00", "Maya", f"action {a['id']}", files[-1], db.now()])
        delivery = {"channel": "fax", "status": "ready", "note": "PDF ready to fax to Dr. Lee's office."}
    elif a["kind"] == "patient_reminder" and a.get("schedule"):
        sch = db.unj(a["schedule"], {})
        if sch.get("cancel"):
            reminders.cancel_schedule(sch["cancel"])
            delivery = {"channel": "whatsapp", "status": "stopped", "note": "The daily reminder is stopped."}
        else:
            s = (reminders.update_schedule(sch["replaces"], sch["times"], a["body"]) if sch.get("replaces")
                 else reminders.create_schedule(a["id"], a["body"], sch["times"]))
            delivery = {"channel": "whatsapp", "status": "scheduled", "schedule_id": s["id"], "send_at": s["next_at"],
                        "send_at_local": s["next_local"], "repeat": f"Every day at {s['times_local']}"}
    elif a["kind"] == "patient_reminder":
        delivery = reminders.schedule(a)
        when = delivery.get("send_at_local")
        label = f"scheduled for {when}" if delivery["status"] == "scheduled" else delivery["status"]
        due = reminders.datetime.fromisoformat(delivery["send_at"]).astimezone(reminders.TZ).isoformat(timespec="minutes")[:16] \
            if delivery.get("send_at") else reminders.now().isoformat(timespec="minutes")[:16]
        with db.tx() as c:
            c.execute("INSERT INTO reminders (circle_id, text, due, who, source, created_at) VALUES (?,?,?,?,?,?)",
                      [config.CIRCLE_ID, f"WhatsApp to {whatsapp.patient_label()}: \"{a['body']}\" ({label})", due, whatsapp.patient_label(), f"action {a['id']}", db.now()])
    with db.tx() as c:
        c.execute("UPDATE actions SET status='approved', checked_numbers=?, decided_by=?, decided_at=?, files=?, delivery=? WHERE id=?",
                  [int(bool(checked_numbers)), by, db.now(), db.j(files), db.j(delivery), action_id])
    rules.run()
    return present(_row(action_id))


def reject(action_id: int, reason: str, by: str = "Maya") -> dict[str, Any]:
    a = _row(action_id)
    if a["status"] != "pending":
        raise ValueError(f"action {action_id} is {a['status']}")
    with db.tx() as c:
        c.execute("UPDATE actions SET status='rejected', reject_reason=?, decided_by=?, decided_at=? WHERE id=?",
                  [reason[:500], by, db.now(), action_id])
    return present(_row(action_id))
