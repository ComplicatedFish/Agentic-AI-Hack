"""Golden test (proposal 12/13): seed, run rules, exactly six items; a re-run inserts nothing."""
from app import db, rules
import seed as seeder

EXPECTED = {
    "fact_conflict:org:summit-blue:partd-cd-appeals:fax_number": "high",
    "refill_runway:med_apixaban:2026-12-19": "normal",
    "refill_blocked_by_pa:med_apixaban": "urgent",
    "appeal_deadline:ap_2": "urgent",
    "deadline_collision:ap_2:med_apixaban": "urgent",
    "promise_overdue:pr_1": "high",
}


def test_golden_six_items():
    seeder.seed(with_memory=False)
    items = rules.open_items()
    assert {i["dedupe_key"]: i["severity"] for i in items} == EXPECTED
    collision = next(i for i in items if i["kind"] == "deadline_collision")
    assert collision["rule_inputs"]["expected_decision"] == "2026-12-22"
    assert collision["rule_inputs"]["runout_date"] == "2026-12-19"
    conflict = next(i for i in items if i["kind"] == "fact_conflict")
    assert {v["value"] for v in conflict["rule_inputs"]["values"]} == {"+18005550100", "+18005550142"}
    assert [p["predicate"] for p in conflict["rule_inputs"]["paired_with"]] == ["pa_submitted_to_fax"]


def test_rerun_inserts_nothing():
    seeder.seed(with_memory=False)
    n = db.one("SELECT COUNT(*) AS n FROM open_items")["n"]
    again = rules.run()
    assert again == {"opened": [], "resolved": []}
    assert db.one("SELECT COUNT(*) AS n FROM open_items")["n"] == n == 6
