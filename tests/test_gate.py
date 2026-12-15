"""The approve gate: 409 until the conflicting number is checked; then PDF + .ics + promise."""
import pytest

from app import actions, config, db, rules
import seed as seeder


def test_refax_uses_letter_number_and_gate_blocks_until_checked():
    seeder.seed(with_memory=False)
    item = next(i for i in rules.open_items() if i["kind"] == "fact_conflict")
    a = actions.draft("refax_request", item["id"])
    assert "1-800-555-0142" in a["body"]          # the letter's number, not the call's
    assert a["needs_check"]
    with pytest.raises(actions.GateError):
        actions.approve(a["id"], checked_numbers=False)
    done = actions.approve(a["id"], checked_numbers=True)
    assert done["status"] == "approved"
    assert any(f.endswith(".pdf") for f in done["files"]) and any(f.endswith(".ics") for f in done["files"])
    for f in done["files"]:
        assert (config.OUT_DIR / f).exists()
    assert db.one("SELECT * FROM promises WHERE id=?", [f"pr_action_{a['id']}"])


def test_patient_reminder_has_no_health_details():
    seeder.seed(with_memory=False)
    a = actions.draft("patient_reminder")
    assert a["body"] == "Hi Ruth, Maya has a reminder for you."
    done = actions.approve(a["id"], checked_numbers=False)
    assert done["delivery"]["status"] in {"preview", "sent"}


def test_minimal_mode_blocks_health_words(monkeypatch):
    from app import config, whatsapp

    monkeypatch.setattr(config, "WHATSAPP_DETAIL", "minimal")
    with pytest.raises(ValueError):
        whatsapp.assert_content_free("Hi Ruth, take your apixaban.")
    monkeypatch.setattr(config, "WHATSAPP_DETAIL", "detailed")
    whatsapp.assert_content_free("Hi Ruth, take your apixaban.")
