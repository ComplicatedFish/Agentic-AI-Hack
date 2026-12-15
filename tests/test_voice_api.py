"""The app side of voice mode: the record the bot starts from, runtime recall, and the relay."""
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import seed as seeder
from app import config
from app.main import app


def test_voice_context_has_open_items_and_conflict():
    seeder.seed(with_memory=False)
    text = TestClient(app).get("/api/voice/context").json()["text"]
    assert "Supply runs out Sat Dec 19" in text
    assert "CONFLICT" in text and "1-800-555-0100" in text and "1-800-555-0142" in text


def test_memory_recall_endpoint():
    seeder.seed(with_memory=True)
    out = TestClient(app).post("/api/memory/recall", json={"query": "What did Dana say about the fax number?"}).json()
    assert out["results"] and any("0100" in r["text"] for r in out["results"])


def test_relay_closes_when_voice_is_down(monkeypatch):
    monkeypatch.setattr(config, "VOICE_URL", "ws://127.0.0.1:9/ws")  # nothing listens there
    with TestClient(app).websocket_connect("/api/voice/ws") as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_bytes()
    assert e.value.code == 1011
