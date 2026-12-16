"""Your own data: start blank, fill in the People page, change things from chat and calls,
and check that SQLite, the rules and the memory cards all follow."""
from fastapi.testclient import TestClient

import seed as seeder
from app import config, db, memory, people
from app.main import app


def _blank(c: TestClient) -> dict:
    r = c.post("/api/reset", json={"mode": "blank"})
    assert r.status_code == 200
    return r.json()


def _cards() -> dict[str, dict]:
    people.flush()
    return {r["entity"]: r for r in db.rows("SELECT * FROM cards")}


def test_start_blank_clears_record_and_memory():
    seeder.seed(with_memory=True)
    c = TestClient(app)
    v = _blank(c)
    assert v["person"]["kind"] == "own" and not v["person"]["patient"]
    assert v["medications"] == [] and v["contacts"] == [] and v["open_items"] == []
    home = c.get("/api/home").json()
    assert home["needs_you"] == [] and home["other_items"] == []
    for ds in memory.CIRCLE_DATASETS:  # nothing of Ruth's is left to recall
        assert not [h for h in memory.recall("apixaban Summit Blue fax", [ds])]


def test_form_changes_update_rules_and_memory_cards():
    c = TestClient(app)
    _blank(c)
    res = c.post("/api/people/changes", json={"ops": [
        {"op": "set_person", "patient": "Joan Park", "preferred_name": "Grandma", "owner": "Sam", "owner_relation": "grandson",
         "insurer": "Acme Health"},
        {"op": "upsert_medication", "name": "metoprolol 25 mg", "last_fill": "2026-11-20", "days_supply": 30, "pharmacy": "CVS"},
        {"op": "upsert_contact", "name": "Dr. Patel", "role": "doctor", "phone": "503-555-0123"},
    ]}).json()
    assert not res["errors"]
    # Nov 20 + 30 days = Dec 20, 5 days after CARELOOP_TODAY (Dec 15): the refill rule opens an item.
    assert any(ch["kind"] == "opened" and "Metoprolol 25 mg runs out Sun Dec 20" in ch["text"] for ch in res["changes"])

    cards = _cards()
    assert set(cards) == {"person", "medication:med_metoprolol_25_mg", "contact:ct_dr_patel"}
    assert "Joan Park" in cards["person"]["text"] and "Grandma" in cards["person"]["text"]
    assert "runs out Sun Dec 20" in cards["medication:med_metoprolol_25_mg"]["text"]
    assert "1-503-555-0123" in cards["contact:ct_dr_patel"]["text"]

    v = c.get("/api/people").json()
    assert v["person"]["patient"] == "Joan Park"
    assert v["medications"][0]["days_left"] == 5
    assert all(ch["memory_status"] in ("done", "none") for ch in v["changes"])
    assert v["memory"]["pending"] == 0

    # Recall answers from the new cards.
    hits = memory.recall("When does metoprolol run out?", memory.CIRCLE_DATASETS)
    assert any("Dec 20" in h["text"] for h in hits)


def test_update_forgets_old_card_and_keeps_number_history():
    c = TestClient(app)
    old = _cards()["contact:ct_dr_patel"]
    res = c.post("/api/people/changes", json={"ops": [
        {"op": "upsert_contact", "name": "Dr. Patel", "phone": "503-555-0199"},
        {"op": "upsert_medication", "name": "metoprolol", "last_fill": "2026-12-15", "days_supply": 90},
    ]}).json()
    texts = [ch["text"] for ch in res["changes"]]
    assert any("phone 1-503-555-0123 → 1-503-555-0199" in t for t in texts)
    assert any(ch["kind"] == "resolved" and "Metoprolol" in ch["text"] for ch in res["changes"])  # 90 more days: no longer urgent

    new = _cards()["contact:ct_dr_patel"]
    assert new["data_id"] != old["data_id"] and "0199" in new["text"]
    ds_items = memory.get()._load()["careloop_calls"] if memory.get().name == "local" else None
    if ds_items is not None:  # the old card is really gone from memory
        assert old["data_id"] not in {i["id"] for i in ds_items}

    v = c.get("/api/people").json()
    patel = next(ct for ct in v["contacts"] if ct["name"] == "Dr. Patel")
    assert [(h["value"], h["status"]) for h in patel["history"]] == [("1-503-555-0123", "superseded"), ("1-503-555-0199", "current")]
    ch = next(x for x in v["changes"] if x["entity"] == "contact:ct_dr_patel" and x["op"] == "upsert_contact" and x["before"])
    assert [s["op"] for s in ch["memory"]] == ["forget", "remember"]


def test_chat_proposal_confirm_and_discard(monkeypatch):
    monkeypatch.setattr(config, "DEMO_MODE", True)  # the rule extractor: no Claude call in tests
    c = TestClient(app)
    p = c.post("/api/updates/propose", json={"text": "Metoprolol was refilled today for 30 days"}).json()
    assert [x["op"] for x in p["changes"]] == ["upsert_medication"]
    assert p["changes"][0]["statement"].startswith("Update metoprolol 25 mg")
    res = c.post(f"/api/updates/{p['id']}/confirm", json={}).json()
    assert any("days supply 90 → 30" in ch["text"] for ch in res["changes"])
    assert c.post(f"/api/updates/{p['id']}/confirm", json={}).status_code == 409  # only once

    q = c.post("/api/updates/propose", json={"text": "What's coming up for Grandma?"}).json()
    assert q["changes"] == []  # questions go to the ask agent

    n = c.post("/api/updates/propose", json={"text": "Grandma prefers calls after 10am"}).json()
    assert n["changes"][0]["op"] == "add_note"
    c.post(f"/api/updates/{n['id']}/discard")
    assert db.one("SELECT COUNT(*) AS n FROM notes")["n"] == 0


def test_call_on_own_data_updates_people(monkeypatch):
    monkeypatch.setattr(config, "DEMO_MODE", True)
    c = TestClient(app)
    call = c.post("/api/calls", json={"contact": "Dr. Patel", "text": "Dr. Patel's fax is 503-555-0177"}).json()
    assert call["card"] == []  # no Summit Blue facts on your own data
    assert call["updates"][0]["op"] == "upsert_contact"
    done = c.post(f"/api/calls/{call['id']}/confirm", json={}).json()
    assert any("fax 1-503-555-0177" in ch["text"] for ch in done["changes"])
    v = c.get("/api/people").json()
    assert next(ct for ct in v["contacts"] if ct["name"] == "Dr. Patel")["fax"] == "+15035550177"


def test_names_follow_the_profile():
    c = TestClient(app)
    rem = c.post("/api/actions", json={"kind": "patient_reminder"}).json()
    assert rem["body"] == "Hi Joan, Sam has a reminder for you."
    assert "Joan Park" in c.get("/api/voice/context").json()["text"]
    assert c.post("/api/actions", json={"kind": "refax_request"}).status_code == 409


def test_load_sample_brings_ruth_back():
    c = TestClient(app)
    v = c.post("/api/reset", json={"mode": "sample"}).json()
    assert v["person"]["patient"] == "Ruth Alvarez" and v["person"]["kind"] == "sample"
    home = c.get("/api/home").json()
    assert len(home["needs_you"]) == 5 and len(home["other_items"]) == 1


def test_a_different_person_never_replaces_the_one_cared_for(monkeypatch):
    """'Add a new patient, Arnav Nepal' must not rename John Doe; a spelling fix still may."""
    from app import people
    from app.main import app
    from fastapi.testclient import TestClient

    c = TestClient(app)
    c.post("/api/reset", json={"mode": "blank"})
    c.post("/api/people/changes", json={"ops": [{"op": "set_person", "patient": "John Doe"}]})
    monkeypatch.setattr(people, "extract", lambda text: ([{"op": "set_person", "patient": "Arnav Nepal", "conditions": "schizophrenia"},
                                                          {"op": "upsert_contact", "name": "Dr. Bob Smith", "role": "psychiatrist"}], "test"))
    p = people.propose("add a new patient, arnav nepal, schizophrenia, his psychiatrist is Dr. Bob Smith")
    assert p["changes"] == [] and "one person at a time" in p["notice"] and "John Doe" in p["notice"]
    assert people.profile()["patient"] == "John Doe" and not db.rows("SELECT * FROM proposals")
    monkeypatch.setattr(people, "extract", lambda text: ([{"op": "set_person", "patient": "Jon Doe"}], "test"))
    assert people.propose("fix his name, Jon Doe")["changes"]  # close spelling: allowed, still confirmed by the user
    monkeypatch.setattr(people, "extract", lambda text: ([{"op": "set_person", "patient": "Arnav Nepal"}], "test"))
    assert people.propose("John's name is actually Arnav Nepal")["changes"]  # said outright: allowed
    monkeypatch.setattr(people, "extract", lambda text: ([{"op": "set_person", "name": "Arnav Nepal"}], "test"))
    assert people.propose("add a new patient arnav nepal")["notice"]  # the name in the name field counts too
    monkeypatch.setattr(people, "extract", lambda text: ([{"op": "set_person"}], "test"))
    p = people.propose("add a new patient Ramesh Reddy, age 45, diabetes")  # Claude left the name out
    assert p["notice"] and p["changes"] == []
    assert people.propose("John got a flu shot")["changes"] == []  # an empty change is dropped, never "saved"
    people.flush()
    seeder.seed(with_memory=False)  # leave the sample data for the tests after this one
