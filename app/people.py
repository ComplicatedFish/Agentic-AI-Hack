"""People: the person cared for, their circle, contacts, medicines, insurance, promises and notes.

Changes come from the People page (form), a chat message or a logged call. Each one:
1. writes SQLite (the rules and the People page read it),
2. is logged in `changes` with before and after, so the page can show what changed and why,
3. re-runs the rules (items open and close),
4. rewrites that entity's card in Cognee: the old card is forgotten, the new one remembered.

Step 4 runs on a background worker because Cognee's remember can take a while; the change row
shows "updating memory" until it is done. `flush()` waits for the worker (tests use it).
"""
from __future__ import annotations

import logging
import queue
import difflib
import re
import threading
from datetime import date, timedelta
from typing import Any

from . import config, db, facts, llm, memory, rules

log = logging.getLogger("careloop.people")

# Where each kind of card lives in Cognee. Recall searches all three.
DATASET = {
    "person": "careloop_calls", "member": "careloop_calls", "contact": "careloop_calls",
    "promise": "careloop_calls", "note": "careloop_calls",
    "medication": "careloop_schedule",
    "prior_auth": "careloop_insurance", "appeal": "careloop_insurance",
}
PA_STATUSES = ("none", "submitted", "approved", "denied")
APPEAL_STATUSES = ("not_filed", "filed", "approved", "denied")


# ---------------------------------------------------------------- profile
def circle() -> dict[str, Any]:
    return db.one("SELECT * FROM circles WHERE id=?", [config.CIRCLE_ID]) or {}


def profile() -> dict[str, Any]:
    """Names the prompts and messages use. The sample circle gives Ruth / Mom / Maya."""
    c = circle()
    patient = (c.get("patient") or "").strip()
    preferred = (c.get("preferred_name") or "").strip()
    owner = (c.get("owner") or "").strip()
    first = patient.split()[0] if patient else (preferred or "them")
    return {
        "patient": patient, "preferred_name": preferred, "first": first,
        "owner": owner, "owner_first": owner.split()[0] if owner else "you",
        "owner_relation": (c.get("owner_relation") or "").strip(),
        "insurer": (c.get("insurer") or "").strip(),
        "dob": (c.get("dob") or "").strip(),
        "conditions": (c.get("conditions") or "").strip(),
        "whatsapp": (c.get("whatsapp") or "").strip(),
        "kind": c.get("kind") or "sample",
    }


def who_line() -> str:
    """'Ruth Alvarez ("Mom")' for prompts."""
    p = profile()
    if not p["patient"]:
        return "a family member (no name saved yet)"
    return p["patient"] + (f' ("{p["preferred_name"]}")' if p["preferred_name"] else "")


# ---------------------------------------------------------------- helpers
def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40] or "x"


def _today() -> str:
    return config.TODAY.isoformat()


def _date(v: Any) -> str | None:
    """Accept YYYY-MM-DD, 'today', 'yesterday', 'tomorrow'. Anything else is refused."""
    if v in (None, ""):
        return None
    s = str(v).strip().lower()
    if s == "today":
        return _today()
    if s == "yesterday":
        return (config.TODAY - timedelta(days=1)).isoformat()
    if s == "tomorrow":
        return (config.TODAY + timedelta(days=1)).isoformat()
    try:
        return date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        raise ValueError(f"Not a date: {v!r}. Use YYYY-MM-DD.")


def _int(v: Any) -> int | None:
    if v in (None, ""):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ValueError(f"Not a whole number: {v!r}")


def _phone(v: Any) -> str | None:
    if v in (None, ""):
        return None
    d = re.sub(r"\D", "", str(v))
    if len(d) not in (10, 11):
        raise ValueError(f"Not a phone or fax number: {v!r}")
    return facts.to_e164(str(v))


def _fmt(iso: str | None) -> str:
    return rules.fmt(rules.d(iso)) if iso else ""


def find_med(name: str) -> dict[str, Any] | None:
    """Match 'metoprolol' to 'metoprolol 25 mg'. Exact name first, then the first word."""
    if not name:
        return None
    meds = db.rows("SELECT * FROM medications WHERE circle_id=?", [config.CIRCLE_ID])
    low = name.lower().strip()
    for m in meds:
        if m["name"].lower() == low:
            return m
    word = low.split()[0]
    hits = [m for m in meds if m["name"].lower().split()[0] == word]
    if len(hits) == 1:
        return hits[0]
    hits = [m for m in meds if low in m["name"].lower() or m["name"].lower() in low]
    return hits[0] if len(hits) == 1 else None


def find_contact(name: str) -> dict[str, Any] | None:
    if not name:
        return None
    rows = db.rows("SELECT * FROM contacts WHERE circle_id=?", [config.CIRCLE_ID])
    low = name.lower().strip()
    for r in rows:
        if r["name"].lower() == low:
            return r
    hits = [r for r in rows if low in r["name"].lower() or r["name"].lower() in low]
    return hits[0] if len(hits) == 1 else None


def find_member(name: str) -> dict[str, Any] | None:
    if not name:
        return None
    return db.one("SELECT * FROM members WHERE circle_id=? AND lower(name)=lower(?)", [config.CIRCLE_ID, name.strip()])


def _current_number(contact_id: str, predicate: str) -> dict[str, Any] | None:
    fs = facts.current(subject=contact_id, predicate=predicate)
    return fs[-1] if fs else None


# ---------------------------------------------------------------- memory cards
def _source_tail(label: str, when: str | None = None) -> str:
    # ask.py reads "Source: X, observed YYYY-MM-DD" to label citations.
    return f" Source: {label}, observed {when or _today()}."


def card_for(entity: str, label: str) -> tuple[str, str] | None:
    """(dataset, text) for an entity's Cognee card, or None if it no longer exists."""
    kind, _, key = entity.partition(":")
    p = profile()
    if kind == "person":
        if not p["patient"]:
            return None
        parts = [f"{p['patient']} is the person this CareLoop circle cares for"]
        if p["preferred_name"]:
            parts[0] += f"; the family calls them \"{p['preferred_name']}\""
        if p["owner"]:
            parts.append(f"The main caregiver is {p['owner']}" + (f" ({p['owner_relation']})" if p["owner_relation"] else ""))
        if p["dob"]:
            parts.append(f"Date of birth: {p['dob']}")
        if p["conditions"]:
            parts.append(f"Conditions: {p['conditions']}")
        if p["insurer"]:
            parts.append(f"Drug insurance: {p['insurer']}")
        return DATASET["person"], ". ".join(parts) + "." + _source_tail(label)
    if kind == "member":
        m = db.one("SELECT * FROM members WHERE id=?", [key])
        if not m or m["status"] != "active":
            return None
        rel = f", {m['relation']}" if m["relation"] else ""
        ph = f" Phone {facts.pretty_phone(m['phone'])}." if m.get("phone") else ""
        return DATASET["member"], f"{m['name']} is in {p['first']}'s care circle{rel} (role: {m['role'] or 'helper'}).{ph}" + _source_tail(label)
    if kind == "contact":
        c = db.one("SELECT * FROM contacts WHERE id=?", [key])
        if not c:
            return None
        bits = [f"Contact for {p['first']}: {c['name']}" + (f" ({c['role']})" if c.get("role") else "")]
        if c.get("phone"):
            bits.append(f"phone {facts.pretty_phone(c['phone'])}")
        if c.get("fax"):
            bits.append(f"fax {facts.pretty_phone(c['fax'])}")
        return DATASET["contact"], ", ".join(bits) + "." + _source_tail(label)
    if kind == "medication":
        m = db.one("SELECT * FROM medications WHERE id=?", [key])
        if not m:
            return None
        if m["status"] != "active":
            return DATASET["medication"], f"{p['first']} no longer takes {m['name']} (stopped)." + _source_tail(label)
        text = f"{p['first']} takes {m['name']}."
        if m["last_fill"] and m["days_supply"]:
            r = rules.runout(m)
            text += (f" Last filled {_fmt(m['last_fill'])}, {m['last_fill'][:4]}, with a {m['days_supply']}-day supply,"
                     f" so it runs out {_fmt(r.isoformat())}, {r.year}.")
        if m["refills"] is not None:
            text += f" Refills left: {m['refills']}."
        if m["pharmacy"]:
            text += f" Pharmacy: {m['pharmacy']}."
        return DATASET["medication"], text + _source_tail(label)
    if kind == "prior_auth":
        pa = db.one("SELECT * FROM prior_auths WHERE id=?", [key])
        if not pa:
            return None
        med = db.one("SELECT name FROM medications WHERE id=?", [pa["med_id"]])
        need = "needs a prior authorization" if pa["required"] else "does not need a prior authorization"
        return DATASET["prior_auth"], (f"{(med or {}).get('name', pa['med_id'])} {need}"
                                       f"{'' if not pa['required'] else '; its status is ' + pa['status'].replace('_', ' ')}."
                                       + _source_tail(label))
    if kind == "appeal":
        a = db.one("SELECT * FROM appeals WHERE id=?", [key])
        if not a:
            return None
        med = db.one("SELECT name FROM medications WHERE id=?", [a["med_id"]])
        to = p["insurer"] or "the insurer"
        text = f"The appeal for {(med or {}).get('name', a['med_id'])} with {to} is {a['status'].replace('_', ' ')}."
        if a["deadline"]:
            text += f" It must reach {to} by {_fmt(a['deadline'])}, {a['deadline'][:4]}."
        if a["filed_at"]:
            text += f" Filed {_fmt(a['filed_at'])}."
        return DATASET["appeal"], text + _source_tail(label)
    if kind == "promise":
        pr = db.one("SELECT * FROM promises WHERE id=?", [key])
        if not pr:
            return None
        ref = f" (ref {pr['ref']})" if pr["ref"] else ""
        state = "This is done." if pr["status"] == "done" else "Still open."
        return DATASET["promise"], f"{pr['made_by']} said they would {pr['what']} by {_fmt(pr['due'])}{ref}. {state}" + _source_tail(label)
    if kind == "note":
        n = db.one("SELECT * FROM notes WHERE id=?", [key])
        if not n:
            return None
        return n["dataset"], f"Note about {p['first']}: {n['title']} ({n['created_at'][:10]})\n\n{n['text']}"
    return None


_q: "queue.Queue[tuple[int, list[str], str]]" = queue.Queue()
_worker: threading.Thread | None = None
_worker_lock = threading.Lock()
_paused = threading.Event()  # set while reset clears memory


def _start_worker() -> None:
    global _worker
    with _worker_lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_work, daemon=True, name="people-memory")
            _worker.start()


def _work() -> None:
    while True:
        path, change_id, entities, label = _q.get()
        try:
            if not _paused.is_set():
                with db.using(path):
                    _sync(change_id, entities, label)
        except Exception as e:  # never kill the worker
            log.warning("memory sync for change %s failed: %s", change_id, e)
            try:
                with db.using(path):
                    _set_memory(change_id, None, "failed", str(e)[:300])
            except Exception:  # the database itself went away (a re-seed): nothing to record it in
                pass
        finally:
            _q.task_done()


def flush(timeout: float = 600) -> None:
    """Wait until every queued memory update is done."""
    _q.join()


def _set_memory(change_id: int, steps: list[dict] | None, status: str, error: str | None = None) -> None:
    with db.tx() as c:
        if steps is not None:
            c.execute("UPDATE changes SET memory=?, memory_status=? WHERE id=?", [db.j(steps), status, change_id])
        else:
            c.execute("UPDATE changes SET memory_status=?, memory_error=? WHERE id=?", [status, error, change_id])


def _sync(change_id: int, entities: list[str], label: str) -> None:
    """Rewrite each entity's card: forget the old card, remember the new one (skip if unchanged)."""
    m = memory.get()
    steps: list[dict[str, Any]] = []
    failed = False
    for entity in entities:
        old = db.one("SELECT * FROM cards WHERE entity=?", [entity])
        new = card_for(entity, label)
        if old and new and old["text"] == new[1]:
            steps.append({"entity": entity, "op": "unchanged", "status": "done"})
            continue
        if old and old["data_id"]:
            ok = m.forget(old["data_id"], old["dataset"])
            steps.append({"entity": entity, "op": "forget", "dataset": old["dataset"], "data_id": old["data_id"],
                          "text": old["text"][:240], "status": "done" if ok else "failed"})
            if not ok:
                failed = True
        if old:
            with db.tx() as c:
                c.execute("DELETE FROM cards WHERE entity=?", [entity])
        if new:
            ds, text = new
            data_id = m.remember(text, ds)
            with db.tx() as c:
                c.execute("INSERT OR REPLACE INTO cards (entity, circle_id, dataset, data_id, text, updated_at) VALUES (?,?,?,?,?,?)",
                          [entity, config.CIRCLE_ID, ds, data_id, text, db.now()])
            steps.append({"entity": entity, "op": "remember", "dataset": ds, "data_id": data_id, "text": text[:240],
                          "status": "done" if data_id else "failed"})
        _set_memory(change_id, steps, "running")
    _set_memory(change_id, steps, "failed" if failed else "done")


def _queue(change_id: int, entities: list[str], label: str) -> None:
    _start_worker()
    _q.put((db.path(), change_id, entities, label))


# ---------------------------------------------------------------- applying changes
def _log_change(source: str, label: str, op: str, entity: str, summary: str,
                before: Any = None, after: Any = None, memory_status: str = "pending") -> int:
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO changes (circle_id, source, source_label, op, entity, summary, before, after, memory, memory_status, created_at)"
            " VALUES (?,?,?,?,?,?,?,?, '[]', ?, ?)",
            [config.CIRCLE_ID, source, label, op, entity, summary, db.j(before), db.j(after), memory_status, db.now()],
        )
        return cur.lastrowid


def _diff(before: dict | None, after: dict, keys: list[str]) -> list[str]:
    out = []
    for k in keys:
        b = (before or {}).get(k)
        a = after.get(k)
        if a is None or a == b:
            continue
        name = k.replace("_", " ")
        show = (lambda v: facts.pretty_phone(v) if isinstance(v, str) and v.startswith("+") else v)
        out.append(f"{name} {show(b)} → {show(a)}" if b not in (None, "") else f"{name} {show(a)}")
    return out


def _set_number(contact: dict, predicate: str, value: str, source: str, label: str) -> list[str]:
    """Phone and fax numbers are facts too, so their history (and any conflict) shows in Why and People."""
    old = facts.current(subject=contact["id"], predicate=predicate)
    if any(f["value"] == value for f in old):
        return []
    new = facts.insert({"id": facts.next_id(), "subject": contact["id"], "predicate": predicate, "value": value,
                        "source": source, "source_label": label, "observed": _today(), "origin": "user_asserted",
                        "dataset": "careloop_calls"})
    for f in old:
        facts.supersede(f["id"], new["id"])
    return [f["id"] for f in old]


def apply_op(op: dict[str, Any], source: str, label: str) -> dict[str, Any] | None:
    """Apply one change. Returns {change_id, entity, kind, text} or None if nothing changed."""
    kind = op.get("op")
    s = lambda k: (str(op[k]).strip() if op.get(k) not in (None, "") else None)  # noqa: E731

    if kind == "set_person":
        before = circle()
        after = {k: s(k) for k in ("patient", "preferred_name", "dob", "conditions", "owner", "owner_relation", "insurer", "whatsapp")}
        if after["whatsapp"] and after["whatsapp"].strip():
            after["whatsapp"] = _phone(after["whatsapp"]) or after["whatsapp"]
        if after["dob"]:
            after["dob"] = _date(after["dob"])
        changed = {k: v for k, v in after.items() if v is not None and v != before.get(k)}
        if not changed:
            return None
        with db.tx() as c:
            if not before:
                c.execute("INSERT INTO circles (id, kind) VALUES (?, 'own')", [config.CIRCLE_ID])
            for k, v in changed.items():
                c.execute(f"UPDATE circles SET {k}=? WHERE id=?", [v, config.CIRCLE_ID])
        text = "Person: " + ", ".join(_diff(before, changed, list(changed)))
        entities = ["person"]
        if "insurer" in changed:  # appeal cards name the insurer
            entities += [f"appeal:{a['id']}" for a in db.rows("SELECT id FROM appeals WHERE circle_id=?", [config.CIRCLE_ID])]
        return _done(source, label, kind, "person", text, before, changed, entities)

    if kind in ("upsert_member", "remove_member"):
        name = s("name")
        if not name:
            raise ValueError("A care circle member needs a name.")
        m = find_member(name)
        if kind == "remove_member":
            if not m:
                return None
            with db.tx() as c:
                c.execute("UPDATE members SET status='removed' WHERE id=?", [m["id"]])
            return _done(source, label, kind, f"member:{m['id']}", f"Removed {m['name']} from the care circle", m, None,
                         [f"member:{m['id']}"])
        fields = {"relation": s("relation"), "role": s("role"), "phone": _phone(op.get("phone"))}
        if m:
            changed = {k: v for k, v in fields.items() if v is not None and v != m.get(k)}
            if not changed and m["status"] == "active":
                return None
            with db.tx() as c:
                for k, v in changed.items():
                    c.execute(f"UPDATE members SET {k}=? WHERE id=?", [v, m["id"]])
                c.execute("UPDATE members SET status='active' WHERE id=?", [m["id"]])
            text = f"{m['name']}: " + (", ".join(_diff(m, changed, list(changed))) or "back in the care circle")
            return _done(source, label, kind, f"member:{m['id']}", text, m, changed, [f"member:{m['id']}"])
        mid = "m_" + slug(name)
        with db.tx() as c:
            c.execute("INSERT OR REPLACE INTO members (id, circle_id, name, role, relation, phone, status) VALUES (?,?,?,?,?,?, 'active')",
                      [mid, config.CIRCLE_ID, name, fields["role"] or "helper", fields["relation"], fields["phone"]])
        rel = f" ({fields['relation']})" if fields["relation"] else ""
        return _done(source, label, kind, f"member:{mid}", f"Added {name}{rel} to the care circle", None,
                     {"name": name, **fields}, [f"member:{mid}"])

    if kind in ("upsert_contact", "remove_contact"):
        name = s("name")
        if not name:
            raise ValueError("A contact needs a name.")
        ct = find_contact(name)
        if kind == "remove_contact":
            if not ct:
                return None
            with db.tx() as c:
                c.execute("DELETE FROM contacts WHERE id=?", [ct["id"]])
            for f in facts.current(subject=ct["id"]):
                with db.tx() as c:
                    c.execute("UPDATE facts SET status='superseded' WHERE id=?", [f["id"]])
            return _done(source, label, kind, f"contact:{ct['id']}", f"Removed contact {ct['name']}", ct, None, [f"contact:{ct['id']}"])
        phone, fax, role = _phone(op.get("phone")), _phone(op.get("fax")), s("role")
        if not ct:
            cid = "ct_" + slug(name)
            while db.one("SELECT id FROM contacts WHERE id=?", [cid]):
                cid += "_2"
            with db.tx() as c:
                c.execute("INSERT INTO contacts (id, circle_id, name, fax, phone, role) VALUES (?,?,?,?,?,?)",
                          [cid, config.CIRCLE_ID, name, fax, phone, role])
            ct_new = db.one("SELECT * FROM contacts WHERE id=?", [cid])
            for pred, v in (("phone_number", phone), ("fax_number", fax)):
                if v:
                    _set_number(ct_new, pred, v, source, label)
            after = {"name": name, "role": role, "phone": phone, "fax": fax}
            bits = _diff(None, after, ["role", "phone", "fax"])
            return _done(source, label, kind, f"contact:{cid}", f"Added contact {name}" + (": " + ", ".join(bits) if bits else ""),
                         None, after, [f"contact:{cid}"])
        changed = {k: v for k, v in {"phone": phone, "fax": fax, "role": role}.items() if v is not None and v != ct.get(k)}
        if not changed:
            return None
        with db.tx() as c:
            for k, v in changed.items():
                c.execute(f"UPDATE contacts SET {k}=? WHERE id=?", [v, ct["id"]])
        retired: list[str] = []
        if "phone" in changed:
            retired += _set_number(ct, "phone_number", changed["phone"], source, label)
        if "fax" in changed:
            retired += _set_number(ct, "fax_number", changed["fax"], source, label)
        text = f"{ct['name']}: " + ", ".join(_diff(ct, changed, list(changed)))
        return _done(source, label, kind, f"contact:{ct['id']}", text, ct, changed, [f"contact:{ct['id']}"])

    if kind in ("upsert_medication", "stop_medication"):
        name = s("name")
        if not name:
            raise ValueError("A medicine needs a name.")
        m = find_med(name)
        if kind == "stop_medication":
            if not m or m["status"] != "active":
                return None
            with db.tx() as c:
                c.execute("UPDATE medications SET status='stopped' WHERE id=?", [m["id"]])
            return _done(source, label, kind, f"medication:{m['id']}", f"Stopped {m['name']}", m, {"status": "stopped"},
                         [f"medication:{m['id']}"], rerun=True)
        fields = {"last_fill": _date(op.get("last_fill")), "days_supply": _int(op.get("days_supply")),
                  "refills": _int(op.get("refills")), "pharmacy": s("pharmacy")}
        if m:
            changed = {k: v for k, v in fields.items() if v is not None and v != m.get(k)}
            if not changed and m["status"] == "active":
                return None
            with db.tx() as c:
                for k, v in changed.items():
                    c.execute(f"UPDATE medications SET {k}=? WHERE id=?", [v, m["id"]])
                c.execute("UPDATE medications SET status='active' WHERE id=?", [m["id"]])
            after = {**m, **changed, "status": "active"}
            bits = _diff(m, changed, list(changed))
            if "last_fill" in changed or "days_supply" in changed:
                if after["last_fill"] and after["days_supply"]:
                    bits.append(f"now runs out {_fmt(rules.runout(after).isoformat())}")
            return _done(source, label, kind, f"medication:{m['id']}", f"{m['name']}: " + (", ".join(bits) or "restarted"),
                         m, changed, [f"medication:{m['id']}"], rerun=True)
        mid = "med_" + slug(name)
        while db.one("SELECT id FROM medications WHERE id=?", [mid]):
            mid += "_2"
        with db.tx() as c:
            c.execute("INSERT INTO medications (id, circle_id, name, last_fill, days_supply, refills, pharmacy, status, source)"
                      " VALUES (?,?,?,?,?,?,?, 'active', ?)",
                      [mid, config.CIRCLE_ID, name, fields["last_fill"], fields["days_supply"], fields["refills"], fields["pharmacy"], label])
        new = db.one("SELECT * FROM medications WHERE id=?", [mid])
        bits = _diff(None, fields, ["last_fill", "days_supply", "refills", "pharmacy"])
        if new["last_fill"] and new["days_supply"]:
            bits.append(f"runs out {_fmt(rules.runout(new).isoformat())}")
        return _done(source, label, kind, f"medication:{mid}", f"Added {name}" + (": " + ", ".join(bits) if bits else ""),
                     None, fields, [f"medication:{mid}"], rerun=True)

    if kind == "set_prior_auth":
        m = find_med(s("name") or "")
        if not m:
            raise ValueError(f"No medicine called {op.get('name')!r}. Add it first.")
        status = (s("status") or "").lower().replace(" ", "_") or None
        if status and status not in PA_STATUSES:
            raise ValueError(f"Prior auth status must be one of {', '.join(PA_STATUSES)}.")
        required = op.get("required")
        pa = db.one("SELECT * FROM prior_auths WHERE med_id=?", [m["id"]])
        after = {"required": int(bool(required)) if required is not None else None, "status": status}
        if pa:
            changed = {k: v for k, v in after.items() if v is not None and v != pa.get(k)}
            if not changed:
                return None
            with db.tx() as c:
                for k, v in changed.items():
                    c.execute(f"UPDATE prior_auths SET {k}=? WHERE id=?", [v, pa["id"]])
            text = f"Prior auth for {m['name']}: " + ", ".join(_diff(pa, changed, list(changed)))
            return _done(source, label, kind, f"prior_auth:{pa['id']}", text, pa, changed, [f"prior_auth:{pa['id']}"], rerun=True)
        pid = "pa_" + m["id"]
        req = 1 if required is None else int(bool(required))
        with db.tx() as c:
            c.execute("INSERT INTO prior_auths VALUES (?,?,?,?,?,?)", [pid, config.CIRCLE_ID, m["id"], req, status or "none", label])
        return _done(source, label, kind, f"prior_auth:{pid}",
                     f"Prior auth for {m['name']}: {'required' if req else 'not required'}, status {status or 'none'}",
                     None, {"required": req, "status": status or "none"}, [f"prior_auth:{pid}"], rerun=True)

    if kind == "set_appeal":
        m = find_med(s("name") or "")
        if not m:
            raise ValueError(f"No medicine called {op.get('name')!r}. Add it first.")
        status = (s("status") or "").lower().replace(" ", "_") or None
        if status and status not in APPEAL_STATUSES:
            raise ValueError(f"Appeal status must be one of {', '.join(APPEAL_STATUSES)}.")
        fields = {"deadline": _date(op.get("deadline")), "status": status, "filed_at": _date(op.get("filed_at"))}
        if fields["status"] == "filed" and not fields["filed_at"]:
            fields["filed_at"] = _today()
        ap = db.one("SELECT * FROM appeals WHERE med_id=? ORDER BY deadline DESC", [m["id"]])
        if ap:
            changed = {k: v for k, v in fields.items() if v is not None and v != ap.get(k)}
            if not changed:
                return None
            with db.tx() as c:
                for k, v in changed.items():
                    c.execute(f"UPDATE appeals SET {k}=? WHERE id=?", [v, ap["id"]])
            text = f"Appeal for {m['name']}: " + ", ".join(_diff(ap, changed, list(changed)))
            return _done(source, label, kind, f"appeal:{ap['id']}", text, ap, changed, [f"appeal:{ap['id']}"], rerun=True)
        if not fields["deadline"]:
            raise ValueError("A new appeal needs a deadline.")
        aid = "ap_" + m["id"]
        with db.tx() as c:
            c.execute("INSERT INTO appeals VALUES (?,?,?,?,?,?,?)",
                      [aid, config.CIRCLE_ID, m["id"], fields["status"] or "not_filed", fields["deadline"], fields["filed_at"], label])
        return _done(source, label, kind, f"appeal:{aid}",
                     f"Appeal for {m['name']}: due {_fmt(fields['deadline'])}, {(fields['status'] or 'not_filed').replace('_', ' ')}",
                     None, fields, [f"appeal:{aid}"], rerun=True)

    if kind == "add_promise":
        who, what, due = s("made_by") or s("name"), s("what"), _date(op.get("due"))
        if not (who and what and due):
            raise ValueError("A promise needs who, what and a due date.")
        pid = f"pr_{slug(who)}_{db.one('SELECT COUNT(*) AS n FROM promises')['n'] + 1}"
        with db.tx() as c:
            c.execute("INSERT INTO promises (id, circle_id, made_by, what, due, ref, status, links, source, created_at)"
                      " VALUES (?,?,?,?,?,?, 'open', '[]', ?, ?)",
                      [pid, config.CIRCLE_ID, who, what, due, s("ref"), label, db.now()])
        return _done(source, label, kind, f"promise:{pid}", f"{who} will {what} by {_fmt(due)}", None,
                     {"made_by": who, "what": what, "due": due, "ref": s("ref")}, [f"promise:{pid}"], rerun=True)

    if kind == "close_promise":
        pid = s("id")
        pr = db.one("SELECT * FROM promises WHERE id=?", [pid]) if pid else None
        if not pr and s("what"):
            hits = [p for p in db.rows("SELECT * FROM promises WHERE circle_id=? AND status='open'", [config.CIRCLE_ID])
                    if s("what").lower() in p["what"].lower() or (s("made_by") or "~").lower() in p["made_by"].lower()]
            pr = hits[0] if len(hits) == 1 else None
        if not pr or pr["status"] != "open":
            return None
        with db.tx() as c:
            c.execute("UPDATE promises SET status='done' WHERE id=?", [pr["id"]])
        return _done(source, label, kind, f"promise:{pr['id']}", f"Done: {pr['made_by']} said they'd {pr['what']}", pr, {"status": "done"},
                     [f"promise:{pr['id']}"], rerun=True)

    if kind == "add_note":
        text = s("text") or s("what")
        if not text:
            raise ValueError("A note needs some text.")
        title = s("title") or (text.split("\n")[0][:60])
        with db.tx() as c:
            cur = c.execute("INSERT INTO notes (circle_id, title, text, dataset, source, created_at) VALUES (?,?,?,?,?,?)",
                            [config.CIRCLE_ID, title, text[:20000], DATASET["note"], label, db.now()])
            nid = cur.lastrowid
        return _done(source, label, kind, f"note:{nid}", f"Note: {title}", None, {"title": title, "chars": len(text)}, [f"note:{nid}"])

    raise ValueError(f"Unknown change {kind!r}")


def _done(source: str, label: str, op: str, entity: str, summary: str, before: Any, after: Any,
          entities: list[str], rerun: bool = False) -> dict[str, Any]:
    cid = _log_change(source, label, op, entity, summary, before, after)
    _queue(cid, entities, label)
    return {"change_id": cid, "entity": entity, "kind": "added" if before is None else ("removed" if after is None else "updated"),
            "text": summary, "rerun": rerun}


def apply(ops: list[dict[str, Any]], source: str = "form", label: str | None = None) -> dict[str, Any]:
    """Apply changes in order, then re-run the rules once. Returns what changed, for the UI."""
    label = label or {"form": "People page", "chat": "Chat", "onboarding": "Setup"}.get(source, source)
    label = f"{label}, {_fmt(_today())}"
    if not circle():
        with db.tx() as c:
            c.execute("INSERT INTO circles (id, kind) VALUES (?, 'own')", [config.CIRCLE_ID])
    changes, errors = [], []
    for i, op in enumerate(ops):
        try:
            r = apply_op(op, source, label)
        except ValueError as e:
            errors.append({"index": i, "error": str(e)})
            continue
        if r:
            changes.append(r)
    result = rules.run()
    for key in result["opened"]:
        item = db.one("SELECT title FROM open_items WHERE dedupe_key=?", [key])
        title = item["title"] if item else key
        changes.append({"kind": "opened", "text": f"New open item: {title}"})
        _log_change(source, label, "rules", key, f"Opened: {title}", memory_status="none")
    for key in result["resolved"]:
        item = db.one("SELECT title FROM open_items WHERE dedupe_key=?", [key])
        title = item["title"] if item else key
        changes.append({"kind": "resolved", "text": f"Closed: {title}"})
        _log_change(source, label, "rules", key, f"Closed: {title}", memory_status="none")
    return {"changes": changes, "errors": errors, "rules": result}


# ---------------------------------------------------------------- extraction (chat and calls)
OPS = ["set_person", "upsert_member", "remove_member", "upsert_contact", "remove_contact", "upsert_medication",
       "stop_medication", "set_prior_auth", "set_appeal", "add_promise", "close_promise", "add_note"]

# Text fields are plain strings ("" = not stated): structured outputs allow at most 16 nullable fields.
_S = {"type": "string"}
SCHEMA = {
    "type": "object",
    "properties": {
        "changes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": OPS},
                    "name": {**_S, "description": "Medicine, contact or member name; for set_prior_auth/set_appeal the medicine"},
                    "id": {**_S, "description": "close_promise: the promise id from the record"},
                    "patient": _S, "preferred_name": _S, "dob": {**_S, "description": "YYYY-MM-DD"},
                    "conditions": {**_S, "description": "The full comma-separated list after the change"}, "owner": _S, "owner_relation": _S, "insurer": _S,
                    "whatsapp": {**_S, "description": "set_person: the person's own WhatsApp number, for reminders"},
                    "relation": _S, "role": _S,
                    "phone": {**_S, "description": "E.164, e.g. +15035550111"}, "fax": {**_S, "description": "E.164"},
                    "last_fill": {**_S, "description": "YYYY-MM-DD"}, "days_supply": {"type": ["integer", "null"]},
                    "refills": {"type": ["integer", "null"]}, "pharmacy": _S,
                    "required": {"type": ["boolean", "null"]}, "status": _S,
                    "deadline": {**_S, "description": "YYYY-MM-DD"}, "filed_at": {**_S, "description": "YYYY-MM-DD"},
                    "made_by": _S, "what": _S, "due": {**_S, "description": "YYYY-MM-DD"}, "ref": _S,
                    "title": _S, "text": _S,
                },
                "required": ["op", "name", "id", "patient", "preferred_name", "dob", "conditions", "owner", "owner_relation", "insurer", "whatsapp", "relation", "role",
                             "phone", "fax", "last_fill", "days_supply", "refills", "pharmacy", "required", "status",
                             "deadline", "filed_at", "made_by", "what", "due", "ref", "title", "text"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["changes"],
    "additionalProperties": False,
}


def _record_summary() -> str:
    """What CareLoop holds now, so the extractor can match 'her heart pill' to an existing medicine."""
    v = view(include_history=False)
    p = v["person"]
    lines = [f"Person: {p['patient'] or '(not set)'}; called {p['preferred_name'] or '-'}; born {p['dob'] or '-'}; "
             f"conditions {p['conditions'] or '-'}; caregiver {p['owner'] or '-'} "
             f"({p['owner_relation'] or '-'}); insurer {p['insurer'] or '-'}"]
    lines += [f"Medicine: {m['name']} (last fill {m['last_fill'] or '?'}, {m['days_supply'] or '?'} days, refills {m['refills']}, "
              f"pharmacy {m['pharmacy'] or '?'}, {m['status']})" for m in v["medications"]]
    lines += [f"Contact: {c['name']} ({c['role'] or '-'}) phone {c['phone'] or '-'} fax {c['fax'] or '-'}" for c in v["contacts"]]
    lines += [f"Care circle: {m['name']} ({m['relation'] or '-'})" for m in v["members"]]
    lines += [f"Prior auth: {x['med_name']} required={bool(x['required'])} status={x['status']}" for x in v["prior_auths"]]
    lines += [f"Appeal: {x['med_name']} deadline {x['deadline']} status {x['status']}" for x in v["appeals"]]
    lines += [f"Promise [{x['id']}]: {x['made_by']} will {x['what']} by {x['due']} ({x['status']})" for x in v["promises"]]
    return "\n".join(lines)


def system_prompt() -> str:
    return f"""You update a caregiver's record in CareLoop from what they tell you. Today is {_today()} ({config.TODAY.strftime('%A')}).
CareLoop tracks medicine logistics for {who_line()}: medicines and refills, contacts and their phone/fax numbers,
the care circle, prior authorizations, appeals, promises people made, and notes.

Turn the message into changes. Rules:
- Only what the message states. Never invent numbers, dates or names. Text fields you don't know are "" and
  number or yes/no fields you don't know are null.
- A field left empty is left unchanged, so for an update give only what changed plus the name.
- Match existing names from the record below (e.g. "her heart pill" or "metoprolol" -> the existing medicine name).
- Dates as YYYY-MM-DD, worked out from today. "Refilled today" sets last_fill to today. Phone and fax in E.164 (+1 and 10 digits).
- "X said they'd do Y by Z" is add_promise (made_by X). "X did Y" for an open promise is close_promise (give its id).
- set_person for the person's name, what the family calls them ("Mom"), date of birth, conditions, the caregiver's own name
  and relation, and the insurer. Conditions are the whole comma-separated list after the change (record plus new ones).
- The record below is one person's. If the message adds or describes a DIFFERENT person (a new patient), give
  set_person with that person's full name in patient, plus their details (conditions, doctors, medicines) as usual:
  CareLoop starts a separate record for them. Change the open person's name only to correct it ("his name is
  actually ...").
- prior auth status: none, submitted, approved, denied. Appeal status: not_filed, filed, approved, denied.
- Anything worth remembering that fits nowhere else (allergies, preferences, appointments, how to reach someone) is add_note
  with the user's words as text and a short title.
- A question, a greeting or a request to do something (draft, remind, send) is not a change: return no changes.
- Record what the user says; never add medical advice.

The record now:
{_record_summary()}"""


_REFILL = re.compile(r"^(?:(?:mom|dad|her|his|ruth)(?:'s)?\s+)?(?P<med>[a-z][\w\- ]*?)\s+(?:was|got|has been)?\s*(?:refilled|picked up)"
                     r"(?:\s+(?P<when>today|yesterday|on \d{4}-\d{2}-\d{2}))?(?:.*?(?P<days>\d{1,3})[- ]day)?", re.I)
_NUMBER = re.compile(r"^(?P<who>.+?)(?:'s|’s)\s+(?P<kind>fax|phone)(?: number)? is (?:now )?(?P<num>" + facts.PHONE_RE.pattern + ")", re.I)
_QUESTION = re.compile(r"^(what|when|where|who|why|how|is|are|does|do|did|can|could|should|will|would|has|have|which|tell me|show me|list)\b", re.I)


def _rule_extract(text: str) -> list[dict[str, Any]]:
    """Small deterministic fallback (no Claude, or DEMO_MODE): refills, a contact's number, else a note."""
    t = text.strip().rstrip(".")
    if not t or t.endswith("?") or _QUESTION.match(t):
        return []
    m = _REFILL.match(t)
    if m:
        when = (m.group("when") or "today").replace("on ", "")
        return [{"op": "upsert_medication", "name": m.group("med").strip(), "last_fill": when,
                 "days_supply": int(m.group("days")) if m.group("days") else None}]
    m = _NUMBER.match(t)
    if m:
        return [{"op": "upsert_contact", "name": m.group("who").strip(), m.group("kind").lower(): facts.to_e164(m.group("num"))}]
    return [{"op": "add_note", "title": t[:60], "text": text.strip()}]


def extract(text: str) -> tuple[list[dict[str, Any]], str]:
    text = text.strip()[:2000]
    if not config.DEMO_MODE:
        got = llm.json_call(config.FAST_MODEL, system_prompt(), f"Message: {text}", SCHEMA, max_tokens=3000)
        if got is not None:
            ops = [{k: v for k, v in c.items() if v not in (None, "")} for c in got.get("changes", [])]
            return ops, config.FAST_MODEL
    return _rule_extract(text), "rules"


def preview(ops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each proposed change with a plain statement and what it replaces, for the confirm card."""
    out = []
    for op in ops:
        kind = op.get("op")
        name = op.get("name") or ""
        before, statement = None, ""
        if kind == "upsert_medication":
            m = find_med(name)
            before = m
            bits = []
            if op.get("last_fill"):
                bits.append(f"last filled {_safe_fmt(op['last_fill'])}")
            if op.get("days_supply"):
                bits.append(f"{op['days_supply']}-day supply")
            if op.get("refills") is not None:
                bits.append(f"{op['refills']} refills")
            if op.get("pharmacy"):
                bits.append(f"pharmacy {op['pharmacy']}")
            statement = f"{'Update' if m else 'Add'} {m['name'] if m else name}" + (": " + ", ".join(bits) if bits else "")
        elif kind == "stop_medication":
            statement = f"Stop {name}"
        elif kind == "upsert_contact":
            ct = find_contact(name)
            before = ct
            bits = [f"{k} {facts.pretty_phone(_safe_phone(op[k]))}" for k in ("phone", "fax") if op.get(k)]
            if op.get("role"):
                bits.append(op["role"])
            statement = f"{'Update' if ct else 'Add'} contact {ct['name'] if ct else name}" + (": " + ", ".join(bits) if bits else "")
        elif kind == "remove_contact":
            statement = f"Remove contact {name}"
        elif kind == "upsert_member":
            statement = f"Care circle: {name}" + (f" ({op['relation']})" if op.get("relation") else "")
        elif kind == "remove_member":
            statement = f"Remove {name} from the care circle"
        elif kind == "add_person":
            statement = f"Add {op['patient']} as a new person you care for, with a record of their own"
        elif kind == "set_person":
            bits = [f"{k.replace('_', ' ')}: {op[k]}" for k in ("patient", "preferred_name", "dob", "conditions", "owner", "owner_relation", "insurer", "whatsapp") if op.get(k)]
            statement = "Person: " + ", ".join(bits)
            before = circle()
        elif kind == "set_prior_auth":
            statement = f"Prior auth for {name}: " + ", ".join(
                x for x in [("required" if op.get("required") else "not required") if op.get("required") is not None else "",
                            f"status {op['status']}" if op.get("status") else ""] if x)
        elif kind == "set_appeal":
            bits = [f"due {_safe_fmt(op['deadline'])}" if op.get("deadline") else "", f"status {op['status']}" if op.get("status") else ""]
            statement = f"Appeal for {name}: " + ", ".join(b for b in bits if b)
        elif kind == "add_promise":
            statement = f"Promise: {op.get('made_by') or name} will {op.get('what')} by {_safe_fmt(op.get('due'))}"
        elif kind == "close_promise":
            pr = db.one("SELECT * FROM promises WHERE id=?", [op.get("id")]) if op.get("id") else None
            statement = f"Mark done: {pr['made_by']} said they'd {pr['what']}" if pr else f"Mark done: {op.get('what') or op.get('id')}"
        elif kind == "add_note":
            statement = f"Note: {op.get('title') or (op.get('text') or '')[:60]}"
        out.append({**op, "statement": statement.rstrip(": "), "replaces": _replaces(kind, op, before)})
    return out


def _safe_fmt(v: Any) -> str:
    try:
        return _fmt(_date(v))
    except ValueError:
        return str(v)


def _safe_phone(v: Any) -> str:
    try:
        return _phone(v) or ""
    except ValueError:
        return str(v)


def _replaces(kind: str, op: dict, before: dict | None) -> list[str]:
    if not before:
        return []
    keys = {"upsert_medication": ["last_fill", "days_supply", "refills", "pharmacy"],
            "upsert_contact": ["phone", "fax", "role"],
            "set_person": ["patient", "preferred_name", "dob", "conditions", "owner", "owner_relation", "insurer", "whatsapp"]}.get(kind, [])
    out = []
    for k in keys:
        if op.get(k) in (None, "") or before.get(k) in (None, ""):
            continue
        new = op[k]
        if k in ("phone", "fax"):
            new = _safe_phone(new)
        if k == "last_fill":
            try:
                new = _date(new)
            except ValueError:
                pass
        if str(new) != str(before[k]):
            old = facts.pretty_phone(before[k]) if k in ("phone", "fax") else (_fmt(before[k]) if k == "last_fill" else before[k])
            out.append(f"{k.replace('_', ' ')} was {old}")
    return out


NEW_PERSON = re.compile(r"\b(new|another|second|other|add(?:ing)? an?)\s+(patient|person)\b", re.I)
RENAME = re.compile(r"\b(name is (actually|really)|real name|rename|wrong name|misspel|spelled)", re.I)


_NEW_NAME = re.compile(r"\b(?:new|another|second|other)\s+(?:patient|person)\b[,:]?\s*(?:called|named|is)?\s*"
                       r"([A-Za-z][\w'-]+(?:\s+[A-Za-z][\w'-]+)?)", re.I)
_NOT_NAME = {"age", "aged", "with", "who", "and", "has", "is", "condition", "named", "called", "for", "to"}


def _name_after_new(text: str) -> str:
    """'add a new patient Ramesh Reddy, age 45' -> 'Ramesh Reddy' (when Claude left the name out)."""
    m = _NEW_NAME.search(text)
    if not m:
        return ""
    words = [w for w in m.group(1).split()]
    while words and words[-1].lower() in _NOT_NAME:
        words.pop()
    if not words or words[0].lower() in _NOT_NAME:
        return ""
    return " ".join(w[:1].upper() + w[1:] for w in words)


def _same_person(a: str, b: str) -> bool:
    """A spelling fix or a fuller name is the same person; anything else is someone new."""
    a, b = a.strip().lower(), b.strip().lower()
    if not a or not b or a == b:
        return True
    wa, wb = set(a.split()), set(b.split())
    if wa <= wb or wb <= wa:  # "John" -> "John Doe"
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.8  # "Jon Doe" -> "John Doe"


def other_person(ops: list[dict[str, Any]]) -> str | None:
    """The name of a different person this message would put in place of the one CareLoop follows, if any."""
    current = profile()["patient"]
    for op in ops:
        new = (op.get("patient") or op.get("name") or "").strip() if op.get("op") == "set_person" else ""
        if current and new and not _same_person(current, new):
            return new
    return None


def propose(text: str, source: str = "chat") -> dict[str, Any]:
    ops, extractor = extract(text)
    ops = [o for o in ops if set(o) - {"op", "id"}]  # a change with nothing in it is not a change
    other = None if RENAME.search(text) else other_person(ops)
    if not other and profile()["patient"] and NEW_PERSON.search(text) and not RENAME.search(text):
        other = "someone new"  # "add a new patient ..." even when Claude left the name out
    if other:  # someone new: they get a record of their own, never the open person's
        from . import persons

        name = other if other != "someone new" else _name_after_new(text)
        if not name:
            return {"id": None, "text": text, "changes": [], "extractor": extractor, "status": "blocked",
                    "notice": "What's the new person's full name? Say it like \"Add a new person, Ramesh Reddy, ...\""}
        same = [x["id"] for x in persons.everyone() if x["name"].lower() == name.lower()]
        if same and same[0] != persons.current_id():  # they're already here: it's an update to their record
            with persons.using(same[0]):
                return {**propose(text, source), "person": persons.info(same[0])}
        person_ops = [{**o, "patient": name} for o in ops if o.get("op") == "set_person"]
        ops = [{"op": "add_person", "patient": name}] + person_ops + [o for o in ops if o.get("op") != "set_person"]
        with db.tx() as c:
            cur_ = c.execute("INSERT INTO proposals (circle_id, text, ops, extractor, status, created_at) VALUES (?,?,?,?, 'pending', ?)",
                             [config.CIRCLE_ID, text.strip()[:2000], db.j(ops), extractor, db.now()])
        return {"id": cur_.lastrowid, "text": text, "changes": preview(ops), "extractor": extractor, "status": "pending",
                "new_person": name}
    with db.tx() as c:
        cur = c.execute("INSERT INTO proposals (circle_id, text, ops, extractor, status, created_at) VALUES (?,?,?,?, 'pending', ?)",
                        [config.CIRCLE_ID, text.strip()[:2000], db.j(ops), extractor, db.now()])
        pid = cur.lastrowid
    return {"id": pid, "text": text, "changes": preview(ops), "extractor": extractor, "status": "pending"}


def confirm(proposal_id: int, accept: list[int] | None = None) -> dict[str, Any]:
    p = db.one("SELECT * FROM proposals WHERE id=?", [proposal_id])
    if not p:
        raise KeyError(proposal_id)
    if p["status"] != "pending":
        raise ValueError(f"These changes were already {p['status']}.")
    ops = db.unj(p["ops"], [])
    chosen = [o for i, o in enumerate(ops) if accept is None or i in accept]
    add = next((o for o in chosen if o.get("op") == "add_person"), None)
    if add:  # a new person: their own record, then their details go there, and they're the one open
        from . import persons

        pid = persons.create(add["patient"])
        with persons.using(pid):
            res = apply([o for o in chosen if o.get("op") != "add_person"], "chat", "Chat")
        res["changes"].insert(0, {"kind": "person", "text": f"Added {add['patient']}, with a record of their own"})
        res["person"] = persons.info(pid)
        persons.activate(pid)
    else:
        res = apply(chosen, "chat", "Chat")
    with db.tx() as c:
        c.execute("UPDATE proposals SET status='applied', decided_at=?, result=? WHERE id=?", [db.now(), db.j(res), proposal_id])
    return res


def discard(proposal_id: int) -> None:
    with db.tx() as c:
        c.execute("UPDATE proposals SET status='discarded', decided_at=? WHERE id=? AND status='pending'", [db.now(), proposal_id])


# ---------------------------------------------------------------- the People page
def view(include_history: bool = True) -> dict[str, Any]:
    cid = config.CIRCLE_ID
    p = profile()
    meds = db.rows("SELECT * FROM medications WHERE circle_id=? ORDER BY status, name", [cid])
    for m in meds:
        if m["last_fill"] and m["days_supply"]:
            r = rules.runout(m)
            m["runout"], m["days_left"] = r.isoformat(), (r - config.TODAY).days
        else:
            m["runout"], m["days_left"] = None, None
    names = {m["id"]: m["name"] for m in meds}
    contacts = db.rows("SELECT * FROM contacts WHERE circle_id=? ORDER BY name", [cid])
    pas = db.rows("SELECT * FROM prior_auths WHERE circle_id=?", [cid])
    appeals = db.rows("SELECT * FROM appeals WHERE circle_id=? ORDER BY deadline", [cid])
    for x in pas + appeals:
        x["med_name"] = names.get(x["med_id"], x["med_id"])
    out: dict[str, Any] = {
        "today": _today(),
        "person": {k: p[k] for k in ("patient", "preferred_name", "dob", "conditions", "owner", "owner_relation", "insurer", "whatsapp", "first", "kind")},
        "members": db.rows("SELECT * FROM members WHERE circle_id=? AND status='active' ORDER BY name", [cid]),
        "contacts": contacts,
        "medications": meds,
        "prior_auths": pas,
        "appeals": appeals,
        "promises": db.rows("SELECT * FROM promises WHERE circle_id=? ORDER BY status DESC, due", [cid]),
    }
    if not include_history:
        return out
    for ct in contacts:
        ct["history"] = [{"predicate": f["predicate"], "value": facts.pretty_phone(f["value"]), "source": f["source_label"],
                          "date": _fmt(f["observed"]), "status": f["status"]}
                         for f in db.rows("SELECT * FROM facts WHERE subject=? ORDER BY observed, created_at", [ct["id"]])]
    changes = db.rows("SELECT * FROM changes WHERE circle_id=? ORDER BY id DESC LIMIT 80", [cid])
    for ch in changes:
        ch["before"], ch["after"], ch["memory"] = db.unj(ch["before"]), db.unj(ch["after"]), db.unj(ch["memory"], [])
    out.update({
        "notes": db.rows("SELECT id, title, text, dataset, source, created_at FROM notes WHERE circle_id=? ORDER BY id DESC", [cid]),
        "facts": [{**f, "statement": facts.describe(f)} for f in facts.all_facts()],
        "open_items": [{"id": i["id"], "title": i["title"], "severity": i["severity"], "due": i["due"]} for i in rules.open_items()],
        "changes": changes,
        "memory": {
            "backend": memory.get().name,
            "pending": db.one("SELECT COUNT(*) AS n FROM changes WHERE circle_id=? AND memory_status IN ('pending','running')", [cid])["n"],
            "cards": db.rows("SELECT entity, dataset, data_id, text, updated_at FROM cards WHERE circle_id=? ORDER BY updated_at DESC", [cid]),
            "log": db.rows("SELECT op, dataset, detail, created_at FROM memory_log ORDER BY id DESC LIMIT 25"),
        },
    })
    return out


# ---------------------------------------------------------------- reset
TABLES = ["circles", "members", "contacts", "medications", "appeals", "prior_auths", "promises", "facts", "open_items",
          "answers", "calls", "actions", "reminders", "messages", "scheduled_messages", "schedules", "changes", "cards", "notes", "proposals"]


def _drain() -> None:
    """Drop this person's queued memory updates (other people's wait, then run)."""
    _paused.set()
    keep = []
    try:
        while True:
            item = _q.get_nowait()
            if item[0] != db.path():
                keep.append(item)
            _q.task_done()
    except queue.Empty:
        pass
    _q.join()  # wait for a sync that was already running
    for item in keep:
        _q.put(item)


_reset_lock = threading.Lock()


def wipe() -> None:
    """Delete every row of the circle and empty its Cognee datasets (the build checkpoint stays).
    One reset at a time: a second one waits, then finds everything already empty."""
    with _reset_lock:
        _wipe()


def _wipe() -> None:
    _drain()
    try:
        with db.tx() as c:
            for t in TABLES:
                c.execute(f"DELETE FROM {t}")
            c.execute("DELETE FROM sqlite_sequence")
        for ds in memory.CIRCLE_DATASETS:
            memory.get().empty(ds)
    finally:
        _paused.clear()


def _reset_all() -> None:
    """Back to one person, in the first file."""
    from . import persons

    persons.ensure()
    persons.drop_others()
    with persons.using(persons.FIRST):
        wipe()


def reset_blank() -> dict[str, Any]:
    from . import persons

    _reset_all()
    with persons.using(persons.FIRST):
        return _blank()


def _blank() -> dict[str, Any]:
    with db.tx() as c:
        c.execute("INSERT INTO circles (id, patient, preferred_name, owner, kind) VALUES (?, '', '', '', 'own')", [config.CIRCLE_ID])
    _log_change("reset", "Start blank", "reset", "circle", "Started blank: all data and memory cleared", memory_status="none")
    return view()


def reset_sample() -> dict[str, Any]:
    import seed

    from . import persons

    _reset_all()
    with persons.using(persons.FIRST):
        return _sample(seed)


def _sample(seed) -> dict[str, Any]:
    seed.seed(with_memory=True, wipe=False)
    _log_change("reset", "Sample data", "reset", "circle", "Loaded the sample data (Ruth Alvarez)", memory_status="none")
    return view()
