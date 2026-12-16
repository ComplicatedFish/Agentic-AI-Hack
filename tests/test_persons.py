"""Several people cared for: each has a record of their own, chat finds who a message is about,
and a new patient from chat gets a new record instead of renaming the one open."""
import pytest
from fastapi.testclient import TestClient

import seed as seeder
from app import config, db, people, persons, reminders
from app.main import app


@pytest.fixture()
def c(monkeypatch):
    monkeypatch.setattr(config, "DEMO_MODE", True)
    monkeypatch.setattr(reminders.llm, "json_call", lambda *a, **k: None)
    client = TestClient(app)
    client.post("/api/reset", json={"mode": "blank"})
    client.post("/api/people/changes", json={"ops": [{"op": "set_person", "patient": "John Doe", "owner": "Sam"},
                                                      {"op": "upsert_medication", "name": "Xanax"}]})
    yield client
    people.flush()
    seeder.seed(with_memory=False)  # the tests after these expect the sample


def as_(pid):
    return {"X-CareLoop-Person": pid}


def test_records_are_separate(c):
    r = c.post("/api/persons", json={"name": "Arnav Nepal"}).json()
    pid = r["id"]
    assert pid != persons.FIRST and r["name"] == "Arnav Nepal"
    assert persons.file_for(pid).exists()
    # Arnav is open now, so a request without a header is his; the header picks anyone.
    assert c.get("/api/home").json()["person"]["name"] == "Arnav Nepal"
    c.post("/api/people/changes", json={"ops": [{"op": "upsert_contact", "name": "Dr. Bob Smith", "role": "psychiatrist"}]})
    assert [x["name"] for x in c.get("/api/people").json()["contacts"]] == ["Dr. Bob Smith"]
    john = c.get("/api/people", headers=as_(persons.FIRST)).json()
    assert john["person"]["patient"] == "John Doe" and john["contacts"] == []
    assert [m["name"] for m in john["medications"]] == ["Xanax"]
    # The same doctor for both is two contacts, one in each record (no id clash).
    c.post("/api/people/changes", json={"ops": [{"op": "upsert_contact", "name": "Dr. Bob Smith"}]}, headers=as_(persons.FIRST))
    assert len(c.get("/api/people", headers=as_(persons.FIRST)).json()["contacts"]) == 1
    names = [(p["name"], p["active"]) for p in c.get("/api/persons").json()]
    assert names == [("John Doe", False), ("Arnav Nepal", True)]
    c.post(f"/api/persons/{persons.FIRST}/open")
    assert c.get("/api/home").json()["person"]["name"] == "John Doe"


def test_new_patient_from_chat_gets_their_own_record(c, monkeypatch):
    monkeypatch.setattr(people, "extract", lambda text: ([{"op": "set_person", "patient": "Ramesh Reddy", "conditions": "diabetes"},
                                                          {"op": "upsert_contact", "name": "Dr. Rao", "role": "GP"}], "test"))
    p = c.post("/api/updates/propose", json={"text": "add a new patient Ramesh Reddy, diabetes, his GP is Dr. Rao"}).json()
    assert p["new_person"] == "Ramesh Reddy" and p["person"]["name"] == "John Doe"
    assert p["changes"][0]["statement"].startswith("Add Ramesh Reddy as a new person")
    done = c.post(f"/api/updates/{p['id']}/confirm", headers=as_(p["person"]["id"])).json()
    rid = done["person"]["id"]
    assert done["person"]["name"] == "Ramesh Reddy" and done["person"]["conditions"] == "diabetes"
    ramesh = c.get("/api/people", headers=as_(rid)).json()
    assert [x["name"] for x in ramesh["contacts"]] == ["Dr. Rao"] and ramesh["medications"] == []
    john = c.get("/api/people", headers=as_(persons.FIRST)).json()
    assert john["person"]["patient"] == "John Doe" and john["person"]["conditions"] in ("", None) and john["contacts"] == []
    assert c.get("/api/home").json()["person"]["id"] == rid  # the new person is open


def test_a_message_about_someone_else_goes_to_their_record(c):
    arnav = c.post("/api/persons", json={"name": "Arnav Nepal"}).json()["id"]
    c.post(f"/api/persons/{persons.FIRST}/open")  # John is open...
    d = c.post("/api/actions", json={"kind": "patient_reminder", "request": "Remind Arnav every day at 4pm to take his meds"}).json()
    assert d["person"]["id"] == arnav  # ...but the reminder is Arnav's
    assert d["body"].startswith("Hi Arnav") and d["schedule"]["times"] == ["16:00"]
    c.post(f"/api/actions/{d['id']}/approve", json={}, headers=as_(arnav))
    assert c.get("/api/schedules", headers=as_(arnav)).json()[0]["times"] == ["16:00"]
    assert c.get("/api/schedules", headers=as_(persons.FIRST)).json() == []
    # Two Johns: CareLoop asks who.
    c.post("/api/persons", json={"name": "John Smith"})
    q = c.post("/api/actions", json={"kind": "patient_reminder", "request": "remind John at 7pm to drink water"}).json()
    assert "John Doe or John Smith" in q["clarify"]


def test_reminders_go_out_for_everyone(c):
    arnav = c.post("/api/persons", json={"name": "Arnav Nepal"}).json()["id"]
    for pid in (persons.FIRST, arnav):
        d = c.post("/api/actions", json={"kind": "patient_reminder", "request": "remind him every day at 9am to take his pills"},
                   headers=as_(pid)).json()
        c.post(f"/api/actions/{d['id']}/approve", json={}, headers=as_(pid))
    from datetime import datetime, timedelta, timezone
    later = datetime.now(timezone.utc) + timedelta(days=2)
    sent = []
    for pid in persons.ids():
        with persons.using(pid):
            sent += reminders.run_due(at=later)
    assert len(sent) == 2  # one each, from two records


def test_remove_and_reset(c):
    arnav = c.post("/api/persons", json={"name": "Arnav Nepal"}).json()["id"]
    f = persons.file_for(arnav)
    assert c.delete(f"/api/persons/{arnav}").json()["open"] == persons.FIRST and not f.exists()
    assert c.delete(f"/api/persons/{persons.FIRST}").status_code == 409  # the only one left
    c.post("/api/persons", json={"name": "Ramesh Reddy"})
    c.post("/api/reset", json={"mode": "blank"})
    assert persons.ids() == [persons.FIRST] and db.path() == config.DB_PATH
