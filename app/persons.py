"""The people you care for. Each has their own record: a database file of their own (the first one is
careloop.db, as before; the others careloop.p2.db, careloop.p3.db ...) and their own memory datasets, so
one person's medicines, doctors, notes and reminders never mix with another's.

The registry (table persons) lives in the first file. db.path() says which file the running code works
on: the one a request names (header X-CareLoop-Person), else the person the app has open."""
from __future__ import annotations

import pathlib
import re
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from . import config, db

FIRST = "p1"
_lock = threading.Lock()


def main_file() -> pathlib.Path:
    return config.DB_PATH


def file_for(pid: str) -> pathlib.Path:
    if pid == FIRST:
        return main_file()
    return main_file().with_name(f"{main_file().stem}.{pid}{main_file().suffix}")


@contextmanager
def _registry() -> Iterator[None]:
    with db.using(main_file()):
        yield


def ensure() -> None:
    """Make sure the registry exists and has the first person; open the active one."""
    with _registry():
        db.init()
        if not db.one("SELECT id FROM persons WHERE id=?", [FIRST]):
            with db.tx() as c:
                c.execute("INSERT INTO persons (id, file, status, active, created_at) VALUES (?,?, 'active', 1, ?)",
                          [FIRST, main_file().name, db.now()])
        active = db.one("SELECT id FROM persons WHERE active=1 AND status='active'")
    pid = active["id"] if active else FIRST
    db.set_active(None if pid == FIRST else file_for(pid))


def ids() -> list[str]:
    with _registry():
        db.init()
        out = [r["id"] for r in db.rows("SELECT id FROM persons WHERE status='active' ORDER BY rowid")]
    if not out:  # a fresh or re-seeded database: the first person is always there
        ensure()
        return [FIRST]
    return out


def exists(pid: str | None) -> bool:
    return bool(pid) and pid in ids()


def active_id() -> str:
    with _registry():
        r = db.one("SELECT id FROM persons WHERE active=1 AND status='active'")
    return r["id"] if r else FIRST


def current_id() -> str:
    """The person the running code works on."""
    p = db.path().resolve()
    if p == main_file().resolve():
        return FIRST
    m = re.search(r"\.(p\d+)$", p.stem)
    return m.group(1) if m else FIRST


@contextmanager
def using(pid: str) -> Iterator[None]:
    with db.using(file_for(pid)):
        yield


def activate(pid: str) -> None:
    if not exists(pid):
        raise KeyError(pid)
    with _registry(), db.tx() as c:
        c.execute("UPDATE persons SET active = (id = ?)", [pid])
    db.set_active(None if pid == FIRST else file_for(pid))


def info(pid: str | None = None) -> dict[str, Any]:
    """{id, name, first, preferred_name, conditions, kind} for one person."""
    pid = pid or current_id()
    with using(pid):
        c = db.one("SELECT * FROM circles WHERE id=?", [config.CIRCLE_ID]) or {}
    name = (c.get("patient") or "").strip()
    return {"id": pid, "name": name, "first": name.split()[0] if name else "",
            "preferred_name": c.get("preferred_name") or "", "conditions": c.get("conditions") or "",
            "dob": c.get("dob") or "", "kind": c.get("kind") or "", "whatsapp": c.get("whatsapp") or ""}


def everyone() -> list[dict[str, Any]]:
    act = active_id()
    return [{**info(pid), "active": pid == act} for pid in ids()]


def create(patient: str, **fields: Any) -> str:
    """A new person with a record of their own. Owner (the caregiver) carries over from the open person."""
    with _lock:
        with _registry():
            n = db.one("SELECT COUNT(*) AS n FROM persons")["n"]
            used = {r["id"] for r in db.rows("SELECT id FROM persons")}
        num = n + 1
        while f"p{num}" in used:
            num += 1
        pid = f"p{num}"
        owner = _owner()
        f = file_for(pid)
        if f.exists():  # a leftover from an earlier reset
            f.unlink()
        with using(pid):
            db.init()
            with db.tx() as c:
                c.execute("INSERT INTO circles (id, patient, preferred_name, owner, owner_relation, kind) VALUES (?,?,?,?,?, 'own')",
                          [config.CIRCLE_ID, patient.strip(), "", owner.get("owner") or "", ""])
        with _registry(), db.tx() as c:
            c.execute("INSERT INTO persons (id, file, status, active, created_at) VALUES (?,?, 'active', 0, ?)", [pid, f.name, db.now()])
    return pid


def _owner() -> dict[str, Any]:
    return db.one("SELECT owner FROM circles WHERE id=?", [config.CIRCLE_ID]) or {}


def remove(pid: str) -> None:
    """Take a person off the list. Their file is deleted; the first person's file is the registry, so it's emptied."""
    from . import people

    if not exists(pid):
        raise KeyError(pid)
    was_open = active_id() == pid
    if len(ids()) == 1:
        raise ValueError("This is the only person in CareLoop. Use Reset to start over instead.")
    with using(pid):
        people.wipe()
    with _registry(), db.tx() as c:
        c.execute("UPDATE persons SET status='removed', active=0 WHERE id=?", [pid])
    if pid != FIRST:
        for suffix in ("", "-wal", "-shm"):
            pathlib.Path(str(file_for(pid)) + suffix).unlink(missing_ok=True)
    if was_open:
        activate(ids()[0])


def drop_others() -> None:
    """Back to one person (a reset): remove every other person's record and memory."""
    from . import people

    for pid in ids():
        if pid == FIRST:
            continue
        with using(pid):
            try:
                people.wipe()
            except Exception:
                pass
        for suffix in ("", "-wal", "-shm"):
            pathlib.Path(str(file_for(pid)) + suffix).unlink(missing_ok=True)
    with _registry(), db.tx() as c:
        c.execute("DELETE FROM persons WHERE id != ?", [FIRST])
        c.execute("UPDATE persons SET status='active', active=1 WHERE id=?", [FIRST])
    db.set_active(None)


# ---------------------------------------------------------------- who a message is about
def _names(p: dict[str, Any]) -> set[str]:
    """Full name, first name, and what the family calls them. Not the last name alone: a doctor or a
    relative can share it."""
    out = set()
    name = p["name"].lower().strip()
    if name:
        out.update({name, name.split()[0]})
    if p["preferred_name"]:
        out.add(p["preferred_name"].lower().strip())
    return {n for n in out if len(n) > 1}


def named_in(text: str) -> list[str]:
    """The people a message names."""
    low = re.sub(r"'s\b", "", text.lower())
    return [p["id"] for p in everyone() if any(re.search(rf"\b{re.escape(n)}\b", low) for n in _names(p))]


def target(text: str) -> tuple[str | None, str | None]:
    """(person id, question) for a chat message. The person it names; None when it names nobody (it's about
    the person open). A question back when it names two or more, e.g. two people called John."""
    hits = named_in(text)
    if len(hits) == 1:
        return hits[0], None
    if len(hits) > 1:
        names = [info(h)["name"] for h in hits]
        return None, f"Who is this about: {', '.join(names[:-1])} or {names[-1]}? I keep each person's record separate."
    return None, None
