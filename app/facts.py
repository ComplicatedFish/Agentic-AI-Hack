"""Facts: one sourced statement per row. Conflicts are shown side by side, never resolved silently."""
from __future__ import annotations

import re
from typing import Any

from . import config, db

SUBJECT_NAMES = {
    "org:summit-blue:partd-cd-appeals": "Summit Blue appeals",
}
PREDICATE_NAMES = {
    "fax_number": "fax number",
    "phone_number": "phone number",
    "pa_submitted_to_fax": "prior auth was faxed to",
}


def pretty_phone(e164: str) -> str:
    """+18005550142 -> 1-800-555-0142."""
    d = re.sub(r"\D", "", e164 or "")
    if len(d) == 11 and d.startswith("1"):
        return f"1-{d[1:4]}-{d[4:7]}-{d[7:]}"
    if len(d) == 10:
        return f"1-{d[0:3]}-{d[3:6]}-{d[6:]}"
    return e164


def to_e164(text: str) -> str:
    d = re.sub(r"\D", "", text)
    if len(d) == 10:
        d = "1" + d
    return "+" + d


PHONE_RE = re.compile(r"(?:\+?1[-. ]?)?\(?\d{3}\)?[-. ]?\d{3}[-. ]?\d{4}")


def subject_name(subject: str) -> str:
    """Known demo subjects by name; a contact id by the contact's name."""
    if subject in SUBJECT_NAMES:
        return SUBJECT_NAMES[subject]
    ct = db.one("SELECT name FROM contacts WHERE id=?", [subject])
    return ct["name"] if ct else subject


def describe(f: dict[str, Any]) -> str:
    subj = subject_name(f["subject"])
    val = pretty_phone(f["value"]) if f["value"].startswith("+") else f["value"]
    if f["predicate"] == "pa_submitted_to_fax":
        return f"The prior auth for {subj} was faxed to {val}"
    pred = PREDICATE_NAMES.get(f["predicate"], f["predicate"].replace("_", " "))
    return f"{subj} {pred} {val}"


def card_text(f: dict[str, Any]) -> str:
    """The short text card stored in Cognee. Starts with the fact id so every card is unique."""
    status = "" if f.get("status", "current") == "current" else " (retired)"
    return (
        f"Fact {f['id']}: {describe(f)}{status}. "
        f"Source: {f.get('source_label') or f['source']}, observed {f['observed']}."
    )


def current(subject: str | None = None, predicate: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM facts WHERE circle_id=? AND status='current'"
    params: list[Any] = [config.CIRCLE_ID]
    if subject:
        sql += " AND subject=?"
        params.append(subject)
    if predicate:
        sql += " AND predicate=?"
        params.append(predicate)
    return db.rows(sql + " ORDER BY observed, id", params)


def all_facts() -> list[dict[str, Any]]:
    return db.rows("SELECT * FROM facts WHERE circle_id=? ORDER BY observed, id", [config.CIRCLE_ID])


def get(fact_id: str) -> dict[str, Any] | None:
    return db.one("SELECT * FROM facts WHERE id=?", [fact_id])


def insert(f: dict[str, Any]) -> dict[str, Any]:
    row = {
        "id": f["id"],
        "circle_id": config.CIRCLE_ID,
        "subject": f["subject"],
        "predicate": f["predicate"],
        "value": f["value"],
        "source": f["source"],
        "source_label": f.get("source_label", f["source"]),
        "observed": str(f["observed"]),
        "origin": f.get("origin", "document"),
        "dataset": f.get("dataset", "careloop_calls"),
        "status": f.get("status", "current"),
        "superseded_by": f.get("superseded_by"),
        "created_at": db.now(),
    }
    row["card_text"] = card_text(row)
    with db.tx() as c:
        c.execute(
            f"INSERT OR REPLACE INTO facts ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
            list(row.values()),
        )
    return row


def set_data_id(fact_id: str, data_id: str | None) -> None:
    with db.tx() as c:
        c.execute("UPDATE facts SET cognee_data_id=? WHERE id=?", [data_id, fact_id])


def supersede(old_id: str, new_id: str) -> None:
    with db.tx() as c:
        c.execute("UPDATE facts SET status='superseded', superseded_by=? WHERE id=?", [new_id, old_id])


def next_id() -> str:
    n = db.one("SELECT COUNT(*) AS n FROM facts")["n"]
    i = n + 1
    while get(f"f{i}"):
        i += 1
    return f"f{i}"


def conflicts() -> list[dict[str, Any]]:
    """Same subject + predicate with two or more current values that differ."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for f in current():
        groups.setdefault((f["subject"], f["predicate"]), []).append(f)
    out = []
    for (subject, predicate), fs in groups.items():
        if len({f["value"] for f in fs}) > 1:
            out.append({"subject": subject, "predicate": predicate, "facts": fs})
    return out


def numbers_in_conflict() -> set[str]:
    """Every number that is one side of an open conflict, plus numbers tied to it
    by the same subject (e.g. where the prior auth was sent)."""
    nums: set[str] = set()
    for c in conflicts():
        for f in c["facts"]:
            nums.add(f["value"])
        for f in current(subject=c["subject"]):
            if f["value"].startswith("+"):
                nums.add(f["value"])
    return nums
