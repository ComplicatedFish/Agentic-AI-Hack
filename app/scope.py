"""Scope guard: CareLoop does logistics, never clinical advice."""
from __future__ import annotations

import re

from . import config, llm

SCOPE_REPLY = "I can't advise on that. Want me to draft a question for Dr. Lee's office?"  # sample circle
SCOPE_REPLY_OWN = "I can't advise on that. That's a question for the doctor or pharmacist."

CLINICAL = re.compile(
    r"\b(dose|dosage|dosing|half (a|of) (a |her |the )?(pill|tablet)|cut (the |her )?(pill|tablet)|split (the |her )?(pill|tablet)|"
    r"double (up|the dose)|skip(ping)? (a |her )?(dose|pill)|side[- ]effects?|symptoms?|bleed(ing)?|dizz|"
    r"(should|can|could) (she|he|mom|ruth|i) (take|stop|start|switch)|stop taking|instead of (apixaban|eliquis)|"
    r"safe to (take|mix|stop)|interact(ion)?s?|alternative (drug|medicine|medication)|overdose|allerg)",
    re.I,
)

SCHEMA = {
    "type": "object",
    "properties": {"clinical": {"type": "boolean"}, "why": {"type": "string"}},
    "required": ["clinical", "why"],
    "additionalProperties": False,
}

SYSTEM = (
    "You classify questions sent to CareLoop, a caregiver app for medicine logistics: refills, prior "
    "authorizations, appeals, fax numbers, calls, promises, deadlines and reminders. A question is clinical "
    "if it asks for medical advice: doses, whether to take, stop, split or switch a medicine, drug choice, "
    "side effects, symptoms or interactions. Logistics questions about the same medicine are not clinical."
)


def is_clinical(question: str) -> tuple[bool, str]:
    if CLINICAL.search(question):
        return True, "rule"
    out = llm.json_call(config.FAST_MODEL, SYSTEM, f"Question: {question}", SCHEMA, max_tokens=400)
    if out is not None:
        return bool(out.get("clinical")), "haiku"
    return False, "rule"
