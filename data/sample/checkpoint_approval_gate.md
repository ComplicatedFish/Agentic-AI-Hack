# CareLoop build decision: the approval gate

Entire checkpoint: not yet linked (run: entire session attach <session-id>, then rerun this script with the ID).

## Decision commit fbb6769, Dec 15 2026 21:55

Replace auto-send with an approval gate and a conflict check

Decision: nothing leaves CareLoop without Maya's Approve, and Approve returns
409 while any number in the draft is part of an open fact conflict, until she
ticks "I checked this number".

Why: the first actions.py sent the re-fax request as soon as it drafted it.
Run on the seed data, it told Dr. Lee's office to fax Summit Blue at
1-800-555-0100, the number Dana gave on the Nov 28 call. Summit Blue's Dec 3
letter says appeals go to 1-800-555-0142, and the Dec 1 fax to 0100 is the
reason no request was received. Picking the first fact for a subject
repeated the original mistake, silently.

Now: drafts take the number from Summit Blue's own letter, list every number
they contain with its source, and approve() refuses (GateError -> HTTP 409)
until conflicting numbers are acknowledged. Approve writes the letter PDF,
a follow-up .ics for the appeal deadline and a promise. The WhatsApp reminder
to Ruth is fixed, content-free text.

## What it replaced: commit 5e918f4

Add first actions.py: draft the re-fax request and send it at once

First version, no approval step: it drafts the letter to Dr. Lee's office and
writes it out immediately, taking Summit Blue's appeals fax from the facts
table.

Files changed by the decision:

     app/actions.py     | 198 +++++++++++++++++++++++++++++++++++++++++++++++++----
     app/whatsapp.py    |  56 +++++++++++++++
     tests/test_gate.py |  29 ++++++++
     3 files changed, 271 insertions(+), 12 deletions(-)
