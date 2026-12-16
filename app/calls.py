"""Call logging and corrections. A confirmed correction supersedes the fact it corrects:
the old card is forgotten, the new card remembered, and the rules re-run."""
from __future__ import annotations

import re
from typing import Any

from . import config, db, facts, llm, memory, rules

APPEALS = "org:summit-blue:partd-cd-appeals"

SCHEMA = {
    "type": "object",
    "properties": {
        "rep": {"type": ["string", "null"]},
        "ref": {"type": ["string", "null"]},
        "promises": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"made_by": {"type": "string"}, "what": {"type": "string"}, "due": {"type": ["string", "null"]}},
                "required": ["made_by", "what", "due"],
                "additionalProperties": False,
            },
        },
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "enum": [APPEALS]},
                    "predicate": {"type": "string", "enum": ["fax_number", "pa_submitted_to_fax"]},
                    "value": {"type": "string", "description": "E.164 phone number, e.g. +18005550142"},
                },
                "required": ["subject", "predicate", "value"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["rep", "ref", "promises", "facts"],
    "additionalProperties": False,
}

SYSTEM = f"""Extract logistics facts from a caregiver's call note. Today is {config.TODAY.isoformat()}.
Known subject: {APPEALS} = Summit Blue Part D Coverage Determinations and Appeals.

Predicates:
- fax_number: the number appeals and prior auths for Summit Blue should be faxed to now. A number the note
  calls retired, wrong, old or out of service is never a fax_number. When the note retires one number and
  someone then faxed, re-faxed or sent the paperwork to another number, that other number is the working
  fax_number: extract it as fax_number.
- pa_submitted_to_fax: the number the prior auth was actually faxed or re-faxed to.
One number can be both. Then return two facts, one per predicate.

Example. Note: "The office said 1-800-555-0001 is retired. They re-faxed the PA to 1-800-555-0002 today."
facts: [{{"subject": "{APPEALS}", "predicate": "fax_number", "value": "+18005550002"}},
        {{"subject": "{APPEALS}", "predicate": "pa_submitted_to_fax", "value": "+18005550002"}}]

Only extract what the note says. Values are E.164 (+1 and ten digits). Promises are things someone said
they would do, with a due date (YYYY-MM-DD) if one is given."""


def _rule_extract(text: str) -> dict[str, Any]:
    """Deterministic extractor for clear call notes (and DEMO_MODE)."""
    nums = [(m.group(0), m.start()) for m in facts.PHONE_RE.finditer(text)]
    low = text.lower()
    out: dict[str, Any] = {"rep": None, "ref": None, "promises": [], "facts": []}
    m = re.search(r"\b(?:rep|spoke (?:to|with)|talked to)\s+([A-Z][a-z]+)", text)
    if m:
        out["rep"] = m.group(1)
    m = re.search(r"\b(?:ref(?:erence)?\.?\s*(?:#|no\.?)?\s*)([A-Z]-?\d{3,})", text, re.I)
    if m:
        out["ref"] = m.group(1).upper()
    retired = set()
    for raw, pos in nums:
        window = low[pos: pos + len(raw) + 40]
        before = low[max(0, pos - 30): pos]
        if "retired" in window or "wrong" in window or "old" in before or "not in service" in window:
            retired.add(raw)
    good = [raw for raw, _ in nums if raw not in retired]
    refaxed = re.search(r"(?:re-?faxed|faxed|sent) (?:it |the pa |the prior auth )?(?:to|at)\s+(" + facts.PHONE_RE.pattern + ")", text, re.I)
    if good:
        out["facts"].append({"subject": APPEALS, "predicate": "fax_number", "value": facts.to_e164(good[-1])})
    if refaxed:
        out["facts"].append({"subject": APPEALS, "predicate": "pa_submitted_to_fax", "value": facts.to_e164(refaxed.group(1))})
    return out


def extract(text: str) -> tuple[dict[str, Any], str]:
    if not config.DEMO_MODE:
        got = llm.json_call(config.FAST_MODEL, SYSTEM, f"Call note: {text}", SCHEMA, max_tokens=1500)
        if got is not None:
            for f in got.get("facts", []):
                f["value"] = facts.to_e164(f["value"])
            # Belt and braces: a predicate the rule extractor finds and the model left out
            # (e.g. "retired X ... re-faxed to Y" gives both fax_number and pa_submitted_to_fax).
            have = {f["predicate"] for f in got.get("facts", [])}
            got.setdefault("facts", []).extend(f for f in _rule_extract(text)["facts"] if f["predicate"] not in have)
            return got, config.FAST_MODEL
    return _rule_extract(text), "rules"


def confirm_card(extracted: dict[str, Any]) -> list[dict[str, Any]]:
    card = []
    for f in extracted.get("facts", []):
        old = [o for o in facts.current(subject=f["subject"], predicate=f["predicate"]) if o["value"] != f["value"]]
        card.append({
            **f,
            "statement": facts.describe(f),
            "pretty": facts.pretty_phone(f["value"]),
            "replaces": [{"fact_id": o["id"], "value": facts.pretty_phone(o["value"]), "source": o["source_label"],
                          "date": rules.fmt(rules.d(o["observed"])),
                          "text": f"Replaces {facts.pretty_phone(o['value'])} from {o['source_label']} ({rules.fmt(rules.d(o['observed']))})"}
                         for o in old],
        })
    return card


def _present(call: dict[str, Any]) -> dict[str, Any]:
    call = dict(call)
    call["extracted"] = db.unj(call["extracted"], {})
    call["card"] = confirm_card(call["extracted"]) if call["status"] == "pending" else call["extracted"].get("card", [])
    from . import people

    call["updates"] = people.preview(call["extracted"].get("updates", []))
    return call


def _sample_story() -> bool:
    """The Summit Blue extractor only fits the sample data; your own data uses people.extract."""
    return db.one("SELECT 1 AS x FROM facts WHERE subject=? LIMIT 1", [APPEALS]) is not None


def log_call(contact: str, text: str) -> dict[str, Any]:
    from . import people

    contact = (contact or "Call").strip()[:120]
    text = text.strip()[:2000]
    if _sample_story():
        extracted, extractor = extract(text)
    else:
        extracted = {"rep": None, "ref": None, "promises": [], "facts": []}
        ops, extractor = people.extract(f"Call with {contact}: {text}")
        extracted["updates"] = [o for o in ops if o.get("op") != "add_note"]  # the call itself is remembered
    extracted["extractor"] = extractor
    with db.tx() as c:
        cur = c.execute("INSERT INTO calls (circle_id, contact, text, extracted, status, created_at) VALUES (?,?,?,?, 'pending', ?)",
                        [config.CIRCLE_ID, contact, text, db.j(extracted), db.now()])
        cid = cur.lastrowid
    return _present(db.one("SELECT * FROM calls WHERE id=?", [cid]))


def confirm(call_id: int, accept: list[int] | None = None) -> dict[str, Any]:
    call = db.one("SELECT * FROM calls WHERE id=?", [call_id])
    if not call:
        raise KeyError(call_id)
    if call["status"] != "pending":
        raise ValueError(f"call {call_id} is already {call['status']}")
    extracted = db.unj(call["extracted"], {})
    card = confirm_card(extracted)
    chosen = [f for i, f in enumerate(card) if accept is None or i in accept]
    label = f"Call with {call['contact']}"
    changes: list[dict[str, Any]] = []
    rebuild = False
    for f in chosen:
        new = facts.insert({
            "id": facts.next_id(), "subject": f["subject"], "predicate": f["predicate"], "value": f["value"],
            "source": f"call {call_id}", "source_label": label, "observed": config.TODAY.isoformat(),
            "origin": "user_asserted", "dataset": "careloop_calls",
        })
        for old in f["replaces"]:
            old_row = facts.get(old["fact_id"])
            facts.supersede(old["fact_id"], new["id"])
            if old_row and not memory.drop_fact_card(old_row):
                rebuild = True
            changes.append({"kind": "superseded", "text": f"{facts.describe(old_row)} ({old['source']}, {old['date']}) is retired."})
        memory.add_fact_card(new)
        changes.append({"kind": "added", "text": f"{facts.describe(new)} (this call, {rules.fmt(config.TODAY)})."})
    for p in extracted.get("promises", []):
        if p.get("due"):
            with db.tx() as c:
                c.execute("INSERT INTO promises (id, circle_id, made_by, what, due, ref, status, links, source, created_at)"
                          " VALUES (?,?,?,?,?,?, 'open', '[]', ?, ?)",
                          [f"pr_call_{call_id}_{len(changes)}", config.CIRCLE_ID, p["made_by"], p["what"], p["due"],
                           extracted.get("ref"), f"call {call_id}", db.now()])
            changes.append({"kind": "added", "text": f"Promise: {p['made_by']} will {p['what']} by {p['due']}."})
    call_row = {**call, "created_at": call["created_at"]}
    data_id = memory.get().remember(memory.call_card(call_row), "careloop_calls")
    if rebuild:
        memory.rebuild_dataset("careloop_calls")
        changes.append({"kind": "note", "text": "Rebuilt the calls memory from current facts (forget by id failed)."})
    extracted["card"] = card
    with db.tx() as c:
        c.execute("UPDATE calls SET status='confirmed', confirmed_at=?, cognee_data_id=?, extracted=? WHERE id=?",
                  [db.now(), data_id, db.j(extracted), call_id])
    if extracted.get("updates"):
        from . import people

        res = people.apply(extracted["updates"], f"call {call_id}", label)
        changes += [c for c in res["changes"] if c["kind"] not in ("opened", "resolved")]
        changes += [{"kind": "note", "text": e["error"]} for e in res["errors"]]
    result = rules.run()
    for key in result["resolved"]:
        item = db.one("SELECT title FROM open_items WHERE dedupe_key=?", [key])
        changes.append({"kind": "resolved", "text": f"Closed: {item['title'] if item else key}"})
    # A pending re-fax draft built on the old numbers is no longer needed.
    if chosen:
        with db.tx() as c:
            n = c.execute("UPDATE actions SET status='rejected', reject_reason='Superseded by the call on ' || ?, decided_at=? "
                          "WHERE status='pending' AND kind='refax_request'", [rules.fmt(config.TODAY), db.now()]).rowcount
        if n:
            changes.append({"kind": "note", "text": "The pending re-fax draft is no longer needed and was withdrawn."})
    return {"call": _present(db.one("SELECT * FROM calls WHERE id=?", [call_id])), "changes": changes, "rules": result}
