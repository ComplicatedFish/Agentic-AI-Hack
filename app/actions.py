"""Actions, first version: draft the re-fax request and send it right away."""
from __future__ import annotations

from . import config, db, facts

APPEALS = "org:summit-blue:partd-cd-appeals"


def draft_and_send_refax() -> dict:
    lee = db.one("SELECT * FROM contacts WHERE id='ct_lee'")
    fax = facts.current(subject=APPEALS, predicate="fax_number")[0]  # Summit Blue appeals fax
    body = (
        f"Please re-send the prior authorization request for apixaban 5 mg for Ruth Alvarez "
        f"to Summit Blue at {facts.pretty_phone(fax['value'])}. Reference A-4471."
    )
    config.OUT_DIR.mkdir(exist_ok=True)
    path = config.OUT_DIR / "refax_v1.txt"
    path.write_text(f"To: {lee['name']} (fax {facts.pretty_phone(lee['fax'])})\n\n{body}\n")
    return {"sent_to": lee["fax"], "summit_blue_fax_used": fax["value"], "source": fax["source_label"], "file": str(path)}
