"""SQLite storage: one file, one circle (c_demo), sample or your own data. circle_id is kept so it ports to Postgres later."""
from __future__ import annotations

import json
import pathlib
import sqlite3
from contextvars import ContextVar
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS circles (id TEXT PRIMARY KEY, patient TEXT, preferred_name TEXT, owner TEXT);
CREATE TABLE IF NOT EXISTS members (id TEXT PRIMARY KEY, circle_id TEXT, name TEXT, role TEXT, relation TEXT, status TEXT DEFAULT 'active');
CREATE TABLE IF NOT EXISTS contacts (id TEXT PRIMARY KEY, circle_id TEXT, name TEXT, fax TEXT, phone TEXT);
CREATE TABLE IF NOT EXISTS medications (id TEXT PRIMARY KEY, circle_id TEXT, name TEXT, last_fill TEXT, days_supply INTEGER,
  refills INTEGER, pharmacy TEXT, status TEXT DEFAULT 'active', source TEXT);
CREATE TABLE IF NOT EXISTS appeals (id TEXT PRIMARY KEY, circle_id TEXT, med_id TEXT, status TEXT, deadline TEXT, filed_at TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS prior_auths (id TEXT PRIMARY KEY, circle_id TEXT, med_id TEXT, required INTEGER, status TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS promises (id TEXT PRIMARY KEY, circle_id TEXT, made_by TEXT, what TEXT, due TEXT, ref TEXT,
  status TEXT DEFAULT 'open', links TEXT DEFAULT '[]', source TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS facts (id TEXT PRIMARY KEY, circle_id TEXT, subject TEXT, predicate TEXT, value TEXT,
  source TEXT, source_label TEXT, observed TEXT, origin TEXT, dataset TEXT, status TEXT DEFAULT 'current',
  superseded_by TEXT, card_text TEXT, cognee_data_id TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS open_items (id INTEGER PRIMARY KEY AUTOINCREMENT, circle_id TEXT, kind TEXT, dedupe_key TEXT UNIQUE,
  severity TEXT, title TEXT, due TEXT, rule_inputs TEXT, evidence TEXT, status TEXT DEFAULT 'open',
  opened_at TEXT, resolved_at TEXT);
CREATE TABLE IF NOT EXISTS answers (id INTEGER PRIMARY KEY AUTOINCREMENT, circle_id TEXT, question TEXT, about TEXT,
  text TEXT, sources TEXT, items TEXT, facts TEXT, recall_log TEXT, engine TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY AUTOINCREMENT, circle_id TEXT, contact TEXT, text TEXT,
  extracted TEXT, status TEXT DEFAULT 'pending', cognee_data_id TEXT, created_at TEXT, confirmed_at TEXT);
CREATE TABLE IF NOT EXISTS actions (id INTEGER PRIMARY KEY AUTOINCREMENT, circle_id TEXT, kind TEXT, open_item_id INTEGER,
  title TEXT, recipient TEXT, recipient_number TEXT, body TEXT, numbers TEXT, evidence TEXT, status TEXT DEFAULT 'pending',
  checked_numbers INTEGER DEFAULT 0, decided_by TEXT, decided_at TEXT, reject_reason TEXT, files TEXT DEFAULT '[]',
  delivery TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, circle_id TEXT, text TEXT, due TEXT, who TEXT,
  done INTEGER DEFAULT 0, source TEXT, file TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY AUTOINCREMENT, circle_id TEXT, direction TEXT, channel TEXT,
  counterpart TEXT, body TEXT, status TEXT, external_id TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS scheduled_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, circle_id TEXT, action_id INTEGER,
  channel TEXT, to_label TEXT, to_number TEXT, body TEXT, send_at TEXT, status TEXT DEFAULT 'scheduled', sid TEXT, error TEXT,
  created_at TEXT, sent_at TEXT);
CREATE TABLE IF NOT EXISTS changes (id INTEGER PRIMARY KEY AUTOINCREMENT, circle_id TEXT, source TEXT, source_label TEXT,
  op TEXT, entity TEXT, summary TEXT, before TEXT, after TEXT, memory TEXT DEFAULT '[]', memory_status TEXT DEFAULT 'pending',
  memory_error TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS cards (entity TEXT PRIMARY KEY, circle_id TEXT, dataset TEXT, data_id TEXT, text TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY AUTOINCREMENT, circle_id TEXT, title TEXT, text TEXT, dataset TEXT,
  source TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS proposals (id INTEGER PRIMARY KEY AUTOINCREMENT, circle_id TEXT, text TEXT, ops TEXT, extractor TEXT,
  status TEXT DEFAULT 'pending', result TEXT, created_at TEXT, decided_at TEXT);
CREATE TABLE IF NOT EXISTS persons (id TEXT PRIMARY KEY, file TEXT, status TEXT DEFAULT 'active', active INTEGER DEFAULT 0,
  created_at TEXT);
CREATE TABLE IF NOT EXISTS schedules (id INTEGER PRIMARY KEY AUTOINCREMENT, circle_id TEXT, action_id INTEGER, body TEXT,
  times TEXT, status TEXT DEFAULT 'active', next_at TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS memory_log (id INTEGER PRIMARY KEY AUTOINCREMENT, op TEXT, dataset TEXT, detail TEXT, created_at TEXT);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# Each person cared for has their own database file (see persons.py). A request, a background job or a
# test picks the person with using(); otherwise the person the app has open (set_active) is used.
_person_db: ContextVar[pathlib.Path | None] = ContextVar("careloop_person_db", default=None)
_active_db: pathlib.Path | None = None


def path() -> pathlib.Path:
    """The database file of the person this code is working on."""
    return _person_db.get() or _active_db or config.DB_PATH


def set_active(p: pathlib.Path | None) -> None:
    global _active_db
    _active_db = p


@contextmanager
def using(p: pathlib.Path) -> Iterator[None]:
    token = _person_db.set(pathlib.Path(p))
    try:
        yield
    finally:
        _person_db.reset(token)


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(path(), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# Columns added after the first release; ALTER them into databases made before.
MIGRATIONS = [("actions", "send_at", "TEXT"), ("circles", "insurer", "TEXT"), ("circles", "owner_relation", "TEXT"),
              ("circles", "kind", "TEXT"), ("contacts", "role", "TEXT"),
              ("circles", "dob", "TEXT"), ("circles", "conditions", "TEXT"), ("members", "phone", "TEXT"),
              ("actions", "schedule", "TEXT"), ("scheduled_messages", "schedule_id", "INTEGER"), ("circles", "whatsapp", "TEXT")]


def init() -> None:
    with tx() as c:
        c.executescript(SCHEMA)
        for table, col, typ in MIGRATIONS:
            have = {r["name"] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
            if col not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")


def rows(sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
    with tx() as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]


def one(sql: str, params: tuple | list = ()) -> dict[str, Any] | None:
    r = rows(sql, params)
    return r[0] if r else None


def j(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


def unj(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    return json.loads(value)
