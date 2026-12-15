"""Correction (proposal 13, section 6): confirm the two replacement facts; fact_conflict resolves,
the other five items stay open, and the next answer about the fax number says 0142 only."""
import seed as seeder
from app import ask, calls, facts, memory, rules

DEMO = "Dr. Lee's office confirmed 1-800-555-0100 is retired. They re-faxed to 1-800-555-0142 today."


def test_correction_resolves_conflict_and_changes_answer():
    seeder.seed(with_memory=True)
    before = ask.ask("What's the appeal fax number?")
    assert "1-800-555-0100" in before["text"] and "1-800-555-0142" in before["text"]

    logged = calls.log_call("Dr. Lee's office", DEMO)
    card = logged["card"]
    assert {(c["predicate"], c["value"]) for c in card} == {("fax_number", "+18005550142"), ("pa_submitted_to_fax", "+18005550142")}
    assert all(c["replaces"] for c in card)
    assert card[0]["replaces"][0]["text"].startswith("Replaces 1-800-555-0100")

    out = calls.confirm(logged["id"])
    kinds = {i["kind"] for i in rules.open_items()}
    assert "fact_conflict" not in kinds
    assert kinds == {"refill_runway", "refill_blocked_by_pa", "appeal_deadline", "deadline_collision", "promise_overdue"}
    assert any(c["kind"] == "resolved" for c in out["changes"])
    assert not facts.conflicts()

    memory.improve()
    after = ask.ask("What's the appeal fax number?")
    assert "1-800-555-0142" in after["text"]
    assert "0100" not in after["text"]
    why = ask.why(after["id"])
    assert not why["conflicts"]
    assert any("1-800-555-0100" in h["statement"] for h in why["history"])


def test_old_cards_are_forgotten():
    seeder.seed(with_memory=True)
    logged = calls.log_call("Dr. Lee's office", DEMO)
    calls.confirm(logged["id"])
    hits = memory.recall("Fact f1 Summit Blue appeals fax number 1-800-555-0100", ["careloop_calls"])
    # Cognee's recall text quotes the chunks it used as evidence; the forgotten card must not be one.
    assert not any("Fact f1:" in h["text"] for h in hits)
