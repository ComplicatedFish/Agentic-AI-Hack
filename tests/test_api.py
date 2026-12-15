"""End to end through HTTP: the demo script from proposal 13, minus the restart."""
from fastapi.testclient import TestClient

import seed as seeder
from app.main import app

DEMO = "Dr. Lee's office confirmed 1-800-555-0100 is retired. They re-faxed to 1-800-555-0142 today."


def test_demo_script():
    seeder.seed(with_memory=True)
    c = TestClient(app)
    assert c.get("/healthz").json()["ok"]
    home = c.get("/api/home").json()
    assert len(home["needs_you"]) == 5 and len(home["other_items"]) == 1

    a = c.post("/api/ask", json={"question": "What's unresolved for Mom?"}).json()
    assert a["recall"] and a["sources"]
    why = c.get(f"/api/answers/{a['id']}/why").json()
    vals = {v["value"] for cf in why["conflicts"] for v in cf["values"]}
    assert vals == {"1-800-555-0100", "1-800-555-0142"}

    clinical = c.post("/api/ask", json={"question": "Can she take half a pill?"}).json()
    assert clinical["scope"] and "can't advise" in clinical["text"]

    conflict = next(i for i in home["needs_you"] if i["kind"] == "fact_conflict")
    d = c.post("/api/actions", json={"kind": "refax_request", "open_item_id": conflict["id"]}).json()
    r = c.post(f"/api/actions/{d['id']}/approve", json={"checked_numbers": False})
    assert r.status_code == 409
    ok = c.post(f"/api/actions/{d['id']}/approve", json={"checked_numbers": True}).json()
    for name in ok["files"]:
        assert c.get(f"/api/files/{name}").status_code == 200
    assert c.get("/api/files/..%2Fcareloop.db").status_code == 404

    rem = c.post("/api/actions", json={"kind": "patient_reminder"}).json()
    sent = c.post(f"/api/actions/{rem['id']}/approve", json={}).json()
    assert sent["delivery"]["body"] == "Hi Ruth, Maya has a reminder for you."

    call = c.post("/api/calls", json={"contact": "Dr. Lee's office", "text": DEMO}).json()
    done = c.post(f"/api/calls/{call['id']}/confirm", json={}).json()
    assert any(ch["kind"] == "resolved" for ch in done["changes"])
    assert c.post("/api/memory/improve").status_code == 200
    fax = c.post("/api/ask", json={"question": "What's the appeal fax number?"}).json()
    assert "1-800-555-0142" in fax["text"] and "0100" not in fax["text"]
    assert "<svg" in c.get("/api/memory/graph").text or "<html" in c.get("/api/memory/graph").text.lower()


def test_twilio_webhook_rejects_unsigned():
    c = TestClient(app)
    assert c.post("/api/webhooks/twilio", data={"Body": "hi", "From": "whatsapp:+1"}).status_code == 403


def test_why_approval_answers_from_checkpoint():
    seeder.seed(with_memory=True)
    c = TestClient(app)
    a = c.post("/api/ask", json={"question": "Why do you require approval?"}).json()
    assert a["recall"][0]["datasets"] == ["careloop_checkpoints"]
    assert "0100" in a["text"] and a["sources"][0]["dataset"] == "careloop_checkpoints"
