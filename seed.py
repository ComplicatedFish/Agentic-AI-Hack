"""Seed CareLoop from data/sample/: 3 sources into 3 Cognee datasets, facts into SQLite.

    python seed.py            # seed (wipes careloop.db first)
    python seed.py --keep     # keep an existing careloop.db
"""
from __future__ import annotations
import pathlib

import sys

import yaml

from app import config, db, facts, memory, rules


def load_yaml() -> dict:
    return yaml.safe_load((config.SAMPLE_DIR / "facts.yaml").read_text())


def seed_sql(y: dict) -> None:
    c_ = y["circle"]
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO circles (id, patient, preferred_name, owner, owner_relation, insurer, kind)"
                  " VALUES (?,?,?,?,?,?, 'sample')",
                  [c_["id"], c_["patient"], c_["preferred_name"], c_["owner"], c_.get("owner_relation"), c_.get("insurer")])
        for m in y.get("members", []):
            c.execute("INSERT OR REPLACE INTO members (id, circle_id, name, role, relation) VALUES (?,?,?,?,?)",
                      [m["id"], c_["id"], m["name"], m["role"], m["relation"]])
        for ct in y["contacts"]:
            c.execute("INSERT OR REPLACE INTO contacts (id, circle_id, name, fax, phone, role) VALUES (?,?,?,?,?,?)",
                      [ct["id"], c_["id"], ct["name"], ct.get("fax"), ct.get("phone"), ct.get("role")])
        for m in y["medications"]:
            c.execute("INSERT OR REPLACE INTO medications (id, circle_id, name, last_fill, days_supply, refills, pharmacy, source)"
                      " VALUES (?,?,?,?,?,?,?,?)",
                      [m["id"], c_["id"], m["name"], str(m["last_fill"]), m["days_supply"], m.get("refills"), m.get("pharmacy"), m["source"]])
        for a in y["appeals"]:
            c.execute("INSERT OR REPLACE INTO appeals VALUES (?,?,?,?,?,?,?)",
                      [a["id"], c_["id"], a["med"], a["status"], str(a["deadline"]), a.get("filed_at"), a["source"]])
        for p in y["prior_auths"]:
            c.execute("INSERT OR REPLACE INTO prior_auths VALUES (?,?,?,?,?,?)",
                      [p["id"], c_["id"], p["med"], int(p["required"]), p["status"], p["source"]])
        for p in y["promises"]:
            c.execute("INSERT OR REPLACE INTO promises (id, circle_id, made_by, what, due, ref, status, links, source, created_at)"
                      " VALUES (?,?,?,?,?,?, 'open', ?,?,?)",
                      [p["id"], c_["id"], p["made_by"], p["what"], str(p["due"]), p.get("ref"), db.j(p.get("links", [])), p["source"], db.now()])
        c.execute("INSERT INTO reminders (circle_id, text, due, who, source, created_at) VALUES (?,?,?,?,?,?)",
                  [c_["id"], "Check the apixaban refill. It runs out Sat Dec 19.", "2026-12-17T09:00", "Maya", "rules: refill_runway", db.now()])
    for f in y["facts"]:
        facts.insert(f)


def seed(with_memory: bool = True, wipe: bool = True) -> dict:
    if wipe:  # back to one person: the sample, in the first file
        for f in config.DB_PATH.parent.glob(f"{config.DB_PATH.stem}.p*{config.DB_PATH.suffix}*"):
            f.unlink()
        for suffix in ("", "-wal", "-shm"):
            pathlib.Path(str(config.DB_PATH) + suffix).unlink(missing_ok=True)
        db.set_active(None)
        with db.using(config.DB_PATH):
            return _seed(with_memory, wipe)
    return _seed(with_memory, wipe)


def _seed(with_memory: bool, wipe: bool) -> dict:
    db.init()
    y = load_yaml()
    seed_sql(y)
    loaded = []
    if with_memory and wipe:
        for ds in memory.DATASETS:  # re-seeding must not duplicate what Cognee already holds
            memory.get().empty(ds)
    if with_memory:
        for name, ds in memory.SOURCE_FILES.items():
            memory.add_source(config.SAMPLE_DIR / name, ds)
            loaded.append((name, ds))
            print(f"remembered {name} -> {ds}")
        for f in facts.current():
            memory.add_fact_card(f)
            print(f"remembered card {f['id']} -> {f['dataset']}")
        cp = config.SAMPLE_DIR / "checkpoint_approval_gate.md"
        if cp.exists():
            memory.add_source(cp, "careloop_checkpoints")
            print("remembered checkpoint_approval_gate.md -> careloop_checkpoints")
    result = rules.run()
    print(f"rules: {len(result['opened'])} open items")
    return {"loaded": loaded, **result}


if __name__ == "__main__":
    print(f"memory backend: {memory.get().name}")
    seed(wipe="--keep" not in sys.argv)
