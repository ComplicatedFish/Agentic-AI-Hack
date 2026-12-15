# CareLoop

Caregiver memory for medicine logistics. Track 2: Persistent Personal Agent.

Maya's mom Ruth, 78, takes a blood thinner (apixaban). The refill is stuck behind a prior auth. The paperwork lives in two call notes, a denial letter and a pill bottle, and they disagree about a fax number. CareLoop remembers all of it in Cognee, tells Maya what is still open, drafts the next step and waits for her to approve it. It sends Ruth content-free reminders on WhatsApp.

**Logistics only. CareLoop never gives medical advice.** All data in this repo is synthetic sample data, dated for Tue Dec 15, 2026.

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env        # add LLM_API_KEY (Cognee) and ANTHROPIC_API_KEY (or run `ant auth login`)
./run.sh --seed             # builds web/, seeds, serves API + UI on http://localhost:8100
scripts/restart.sh          # the restart on stage: kill the process, start a fresh one
.venv/bin/python -m pytest -q
```

What runs depends on the keys you set. `/healthz` reports what is live:

| Piece | With keys | Without keys |
|---|---|---|
| Memory | Cognee 1.6 in-process, on disk in `.cognee_data/` (`LLM_API_KEY`) | An offline store with the same interface: datasets, data ids, forget and recall, on disk in `.memory_local/` |
| Ask agent | `claude-sonnet-5-5` with three read-only tools | A deterministic composer that uses the same three tools |
| Call extraction and scope check | `claude-haiku-5-5` | Rule extractor and rule check |
| WhatsApp | Twilio Sandbox | On-screen preview of the exact message |

The rules engine, the approval gate, the PDF and the calendar file are the same in every mode.

## The 3-minute demo

1. `./run.sh --seed`: three sources go into three Cognee datasets and the facts go into SQLite. Then run `scripts/restart.sh`: a fresh process with an empty context.
2. Ask **"What's unresolved for Mom?"** The answer lists the two fax numbers, the appeal due Dec 17, the pills running out Dec 19 before a decision (about Dec 22), the missing prior auth and Dana's overdue promise. Every item has a source. **Why?** shows both fax numbers in red, side by side, with their sources and dates.
3. Type **"Draft the re-fax request"**. Approve is blocked (409) until Maya ticks "I checked these numbers". Approving writes the letter PDF and a follow-up `.ics`, and records a promise. **"Remind Ruth"** drafts "Hi Ruth, Maya has a reminder for you." with no health details. Approving it sends it on WhatsApp, or shows the preview.
4. Log the call: *"Dr. Lee's office confirmed 1-800-555-0100 is retired. They re-faxed to 1-800-555-0142 today."* The confirm card shows what each fact replaces. **Looks right, save** supersedes the old facts, forgets their Cognee cards, remembers the new ones, re-runs the rules (the conflict closes) and runs `cognee.improve`. Run `scripts/restart.sh`, then ask **"What's the appeal fax number?"** The answer is 1-800-555-0142 only. 0100 appears only as retired history in Why.
5. Ask **"Why do you require approval?"** It answers from the build decision in `careloop_checkpoints`.
6. Ask **"Can she take half a pill?"** You get the scope reply, not advice.

## How it fits together

```
web/  React chat (Chat · Approvals · Reminders · Ruth's view), served from web/dist
  │
app/  FastAPI, one process (uvicorn app.main:app)
  ├─ ask.py      Claude + tools: recall_memory, list_open_items, get_facts (no send tool)
  ├─ scope.py    clinical question? → fixed reply
  ├─ rules.py    six rules over SQLite → open_items (dedupe keys, re-run inserts nothing)
  ├─ facts.py    sourced facts, conflicts, supersede
  ├─ calls.py    log a call → extract → confirm card → supersede + forget/remember + rules
  ├─ actions.py  drafts, the approve gate (409), PDF + .ics + promise, WhatsApp
  ├─ memory.py   cognee.remember / recall / forget / improve / visualize_graph
  └─ db.py       SQLite: careloop.db
```

Numbers and dates come from SQLite and the rules engine, which are deterministic. Explanations, the links between sources, and what CareLoop has learned come from Cognee. The LLM explains; it never computes a date. Any phone number in an answer that no tool returned is marked `[unverified]`.

**Cognee datasets:** `careloop_calls` (call notes, call logs, fact cards from calls), `careloop_insurance` (the denial letter and its fact card), `careloop_schedule` (the pill label), `careloop_checkpoints` (the build decision).

**Six rules:** `fact_conflict`, `refill_runway`, `refill_blocked_by_pa`, `appeal_deadline`, `deadline_collision`, `promise_overdue`. The golden test (`tests/test_golden.py`) asserts exactly these six items after seeding.

## Endpoints

| Method | Path | What |
|---|---|---|
| GET | /api/home | Needs you, waiting on others, coming up |
| GET | /api/open-items/{id} | Item with rule inputs and evidence |
| POST | /api/open-items/{id}/done | Mark an item done |
| POST | /api/ask | `{question, about?: "build"}` → answer, sources, answer id |
| GET | /api/answers/{id}/why | Sources, conflicts, rule inputs, history, recall log |
| GET | /api/memory/graph | Graph HTML (visualize_graph) |
| POST | /api/memory/improve | cognee.improve on the circle datasets |
| GET | /api/memory/status | Backend, datasets, recent memory operations |
| POST | /api/calls | Log a call → confirm card |
| POST | /api/calls/{id}/confirm | Save facts, swap cards, re-run rules |
| GET | /api/actions?status= | Approval queue |
| POST | /api/actions | Draft `refax_request` or `patient_reminder` |
| POST | /api/actions/{id}/approve | `{checked_numbers}` → 409 if a conflict isn't acknowledged |
| POST | /api/actions/{id}/reject | `{reason}` |
| GET | /api/files/{name} | The PDF or .ics (names from a fixed pattern) |
| GET, PATCH | /api/reminders | Follow-ups |
| GET | /api/messages | Ruth's WhatsApp thread |
| POST | /api/webhooks/twilio | Ruth's reply, signature checked first; STOP opts her out |
| GET | /healthz | OK, plus what is live |

## The decision checkpoint

The approval gate is a real decision made while building this. The first `actions.py` (commit `5e918f4`) sent the re-fax request as soon as it drafted it. Run on the seed data, it told Dr. Lee's office to fax Summit Blue at 1-800-555-0100, the stale number from Dana's call. Commit `fbb6769` replaced it with the gate and the conflict check, and its message records what we saw. `scripts/checkpoint_excerpt.sh` writes the decision into `data/sample/checkpoint_approval_gate.md`, which `seed.py` remembers into `careloop_checkpoints`.

## Security

- `.env` is git-ignored. `/api/webhooks/twilio` checks Twilio's HMAC signature before it stores anything, and without `TWILIO_AUTH_TOKEN` it returns 403 for every request.
- File downloads only serve names matching `refax_<n>.pdf` or `followup_<n>.ics` that already exist in `out/`.
- Snyk Code: 0 open issues (we fixed a path traversal in the SPA route).
- Snyk Open Source: 2 critical and 5 high, all transitive through `cognee==1.6.13` with no fixed version yet:
  - orjson, through dlt. We set `DLT_USE_JSON=simplejson`, so dlt doesn't parse JSON with it.
  - litellm. Its issues apply to the litellm proxy server, which we don't run.
  - httpx.

## Not today

Voice mode, MyChart (SMART on FHIR), payer APIs, logins and roles, Postgres with row-level security, the Cognee MCP server, the ontology and multiple agents. All of these are specified in proposal 12.
