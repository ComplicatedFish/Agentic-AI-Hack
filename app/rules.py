"""The six MVP rules. Deterministic: numbers and dates come from here, never from the LLM.

Each rule returns {dedupe_key: item}. New keys open items, missing keys resolve items,
and a re-run with nothing changed inserts nothing.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Callable

from . import config, db, facts

REFILL_WARN_DAYS = 7
REFILL_HIGH_DAYS = 3
PA_LOOKAHEAD_DAYS = 10
APPEAL_WARN_DAYS = 5
DECISION_DAYS = 7  # standard decision time if not filed: today + 7

SEVERITY_ORDER = {"urgent": 0, "high": 1, "normal": 2}


def d(s: str) -> date:
    return date.fromisoformat(s)


def fmt(x: date) -> str:
    return x.strftime("%a %b ") + str(x.day)


def runout(med: dict[str, Any]) -> date:
    return d(med["last_fill"]) + timedelta(days=int(med["days_supply"]))


def _meds() -> list[dict[str, Any]]:
    """Active medicines with a fill date and supply (the ones a runout date can be worked out for)."""
    return db.rows("SELECT * FROM medications WHERE circle_id=? AND status='active' AND last_fill IS NOT NULL "
                   "AND last_fill != '' AND days_supply > 0", [config.CIRCLE_ID])


def rule_fact_conflict(today: date) -> dict[str, dict]:
    out = {}
    for c in facts.conflicts():
        names = facts.subject_name(c["subject"])
        vals = [facts.pretty_phone(f["value"]) for f in c["facts"]]
        related = [f for f in facts.current(subject=c["subject"]) if f["predicate"] != c["predicate"]]
        out[f"fact_conflict:{c['subject']}:{c['predicate']}"] = {
            "kind": "fact_conflict",
            "severity": "high",
            "title": f"Two different {facts.PREDICATE_NAMES.get(c['predicate'], c['predicate'])}s for {names}: {' vs '.join(vals)}",
            "due": None,
            "rule_inputs": {
                "subject": c["subject"],
                "predicate": c["predicate"],
                "values": [
                    {"fact_id": f["id"], "value": f["value"], "source": f["source_label"], "observed": f["observed"], "origin": f["origin"]}
                    for f in c["facts"]
                ],
                "paired_with": [{"fact_id": f["id"], "predicate": f["predicate"], "value": f["value"], "source": f["source_label"]} for f in related],
            },
            "evidence": [f["id"] for f in c["facts"]] + [f["id"] for f in related],
        }
    return out


def rule_refill_runway(today: date) -> dict[str, dict]:
    out = {}
    for m in _meds():
        r = runout(m)
        left = (r - today).days
        if left <= REFILL_WARN_DAYS:
            out[f"refill_runway:{m['id']}:{r.isoformat()}"] = {
                "kind": "refill_runway",
                "severity": "high" if left <= REFILL_HIGH_DAYS else "normal",
                "title": f"{m['name'].capitalize()} runs out {fmt(r)} ({left} days)",
                "due": r.isoformat(),
                "rule_inputs": {"last_fill": m["last_fill"], "days_supply": m["days_supply"], "runout": r.isoformat(),
                                "days_left": left, "warn_at": REFILL_WARN_DAYS, "high_at": REFILL_HIGH_DAYS,
                                "explain": f"runout {fmt(r)} = fill {fmt(d(m['last_fill']))} + {m['days_supply']} days"},
                "evidence": [m["source"]],
            }
    return out


def rule_refill_blocked_by_pa(today: date) -> dict[str, dict]:
    out = {}
    for m in _meds():
        r = runout(m)
        left = (r - today).days
        pas = db.rows("SELECT * FROM prior_auths WHERE med_id=?", [m["id"]])
        required = any(p["required"] for p in pas)
        approved = any(p["status"] == "approved" for p in pas)
        if left <= PA_LOOKAHEAD_DAYS and required and not approved:
            out[f"refill_blocked_by_pa:{m['id']}"] = {
                "kind": "refill_blocked_by_pa",
                "severity": "urgent",
                "title": f"The next {m['name']} refill needs a prior auth",
                "due": r.isoformat(),
                "rule_inputs": {"days_left": left, "lookahead": PA_LOOKAHEAD_DAYS, "requires_prior_auth": True,
                                "pa_status": pas[0]["status"] if pas else None, "source": pas[0]["source"] if pas else None},
                "evidence": [p["source"] for p in pas],
            }
    return out


def rule_appeal_deadline(today: date) -> dict[str, dict]:
    out = {}
    for a in db.rows("SELECT * FROM appeals WHERE circle_id=? AND status='not_filed'", [config.CIRCLE_ID]):
        dl = d(a["deadline"])
        left = (dl - today).days
        if left <= APPEAL_WARN_DAYS:
            med = db.one("SELECT name FROM medications WHERE id=?", [a["med_id"]])
            circle = db.one("SELECT insurer FROM circles WHERE id=?", [config.CIRCLE_ID]) or {}
            out[f"appeal_deadline:{a['id']}"] = {
                "kind": "appeal_deadline",
                "severity": "urgent",
                "title": f"Appeal for {med['name'] if med else a['med_id']} must reach {circle.get('insurer') or 'the insurer'} by {fmt(dl)} ({left} days)",
                "due": dl.isoformat(),
                "rule_inputs": {"deadline": dl.isoformat(), "days_left": left, "warn_at": APPEAL_WARN_DAYS, "source": a["source"]},
                "evidence": [a["source"]],
            }
    return out


def rule_deadline_collision(today: date) -> dict[str, dict]:
    out = {}
    for a in db.rows("SELECT * FROM appeals WHERE circle_id=? AND status IN ('not_filed','filed')", [config.CIRCLE_ID]):
        m = db.one("SELECT * FROM medications WHERE id=?", [a["med_id"]])
        if not m or not m["last_fill"] or not m["days_supply"]:
            continue
        base = d(a["filed_at"]) if a["filed_at"] else today
        expected = base + timedelta(days=DECISION_DAYS)
        r = runout(m)
        if expected > r:
            out[f"deadline_collision:{a['id']}:{m['id']}"] = {
                "kind": "deadline_collision",
                "severity": "urgent",
                "title": f"Supply runs out {fmt(r)}, before an appeal decision (about {fmt(expected)})",
                "due": r.isoformat(),
                "rule_inputs": {"runout_date": r.isoformat(), "filed_at": a["filed_at"], "decision_days": DECISION_DAYS,
                                "expected_decision": expected.isoformat(),
                                "explain": f"{'not filed: today' if not a['filed_at'] else 'filed ' + a['filed_at']} + {DECISION_DAYS} days = {fmt(expected)}, after runout {fmt(r)}"},
                "evidence": [m["source"], a["source"]],
            }
    return out


def rule_promise_overdue(today: date) -> dict[str, dict]:
    out = {}
    for p in db.rows("SELECT * FROM promises WHERE circle_id=? AND status='open'", [config.CIRCLE_ID]):
        if d(p["due"]) < today:
            ref = f", ref {p['ref']}" if p["ref"] else ""
            out[f"promise_overdue:{p['id']}"] = {
                "kind": "promise_overdue",
                "severity": "high",
                "title": f"{p['made_by']} said {p['what']} by {fmt(d(p['due']))}{ref}. No update.",
                "due": p["due"],
                "rule_inputs": {"due": p["due"], "days_overdue": (today - d(p["due"])).days, "links": db.unj(p["links"], [])},
                "evidence": [p["source"]],
            }
    return out


RULES: list[Callable[[date], dict[str, dict]]] = [
    rule_fact_conflict,
    rule_refill_runway,
    rule_refill_blocked_by_pa,
    rule_appeal_deadline,
    rule_deadline_collision,
    rule_promise_overdue,
]


def run(today: date | None = None) -> dict[str, list[str]]:
    """Run every rule. Returns {'opened': [...], 'resolved': [...]} dedupe keys."""
    today = today or config.TODAY
    found: dict[str, dict] = {}
    for rule in RULES:
        found.update(rule(today))
    opened, resolved = [], []
    with db.tx() as c:
        existing = {r["dedupe_key"]: dict(r) for r in c.execute("SELECT * FROM open_items WHERE circle_id=?", [config.CIRCLE_ID])}
        for key, item in found.items():
            if key in existing:
                ex = existing[key]
                if ex["status"] == "resolved":  # condition came back
                    c.execute("UPDATE open_items SET status='open', resolved_at=NULL WHERE dedupe_key=?", [key])
                    opened.append(key)
                # keep inputs fresh (days left changes daily) without opening a new item
                c.execute("UPDATE open_items SET title=?, rule_inputs=?, evidence=?, severity=? WHERE dedupe_key=?",
                          [item["title"], db.j(item["rule_inputs"]), db.j(item["evidence"]), item["severity"], key])
                continue
            c.execute(
                "INSERT INTO open_items (circle_id, kind, dedupe_key, severity, title, due, rule_inputs, evidence, status, opened_at)"
                " VALUES (?,?,?,?,?,?,?,?, 'open', ?)",
                [config.CIRCLE_ID, item["kind"], key, item["severity"], item["title"], item["due"],
                 db.j(item["rule_inputs"]), db.j(item["evidence"]), db.now()],
            )
            opened.append(key)
        for key, ex in existing.items():
            if key not in found and ex["status"] == "open":
                c.execute("UPDATE open_items SET status='resolved', resolved_at=? WHERE dedupe_key=?", [db.now(), key])
                resolved.append(key)
    return {"opened": opened, "resolved": resolved}


def open_items() -> list[dict[str, Any]]:
    items = db.rows("SELECT * FROM open_items WHERE circle_id=? AND status='open'", [config.CIRCLE_ID])
    for i in items:
        i["rule_inputs"] = db.unj(i["rule_inputs"], {})
        i["evidence"] = db.unj(i["evidence"], [])
    items.sort(key=lambda i: (SEVERITY_ORDER.get(i["severity"], 9), i["due"] or "9999"))
    return items
