"""Cognee is load-bearing: answers come from recall, and no recall means no answer."""
import seed as seeder
from app import ask, memory


def test_recall_failure_says_so(monkeypatch):
    seeder.seed(with_memory=False)

    def boom(*a, **k):
        raise RuntimeError("cognee is down")

    monkeypatch.setattr(memory, "recall", boom)
    a = ask.ask("What's the appeal fax number?")
    assert a["text"] == ask.MEMORY_DOWN and a["engine"] == "memory-unavailable"
    assert "1-800" not in a["text"] and a["sources"] == []
    assert a["recall"][0]["error"]


def test_empty_recall_says_so(monkeypatch):
    seeder.seed(with_memory=False)
    monkeypatch.setattr(memory, "recall", lambda *a, **k: [])
    a = ask.ask("What's unresolved for Mom?")
    assert a["text"] == ask.MEMORY_EMPTY and a["engine"] == "memory-empty"


def test_answer_cites_cognee():
    seeder.seed(with_memory=True)
    a = ask.ask("What's the appeal fax number?")
    assert a["recall"] and a["recall"][0]["results"] > 0
    assert any(s["kind"] == "memory" for s in a["sources"])
    assert "[unverified]" not in a["text"]
