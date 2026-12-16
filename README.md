# CareLoop

Caregiver memory for medicine logistics. Track 2: Persistent Personal Agent.

Maya's mom Ruth, 78, takes a blood thinner (apixaban). The refill is stuck behind a prior auth. The paperwork lives in two call notes, a denial letter and a pill bottle, and they disagree about a fax number. CareLoop remembers all of it in Cognee, tells Maya what is still open, drafts the next step and waits for her to approve it. It sends Ruth reminders on WhatsApp at the time Maya asks for, and Maya can talk to it hands-free in voice mode.

**Logistics only. CareLoop never gives medical advice.** All data in this repo is synthetic sample data, dated for Tue Dec 15, 2026.

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env        # add LLM_API_KEY (Cognee) and ANTHROPIC_API_KEY (or run `ant auth login`)
./run.sh --seed             # builds web/, seeds, starts the voice bot, serves API + UI on http://localhost:8100
scripts/restart.sh          # the restart on stage: kill the process, start a fresh one
.venv/bin/python -m pytest -q
```

What runs depends on the keys you set. `/healthz` reports what is live:

| Piece | With keys | Without keys |
|---|---|---|
| Memory | Cognee 1.6 in-process, on disk in `.cognee_data/` (`LLM_API_KEY`) | An offline store with the same interface: datasets, data ids, forget and recall, on disk in `.memory_local/` |
| Ask agent | `claude-sonnet-5-5`, answering from Cognee recall | A deterministic composer over the same recalled passages |
| Call extraction and scope check | `claude-haiku-5-5` | Rule extractor and rule check |
| WhatsApp | Twilio Sandbox | On-screen preview of the exact message |
| Voice mode | Pipecat: Deepgram nova-3 STT → `claude-haiku-5-5` → Deepgram Aura-2 TTS (`DEEPGRAM_API_KEY`) | Mic button says why it can't start |

The rules engine, the approval gate, the PDF and the calendar file are the same in every mode.

## Voice mode

Tap **Talk** under the chat box, then just speak. Deepgram transcribes, Claude Haiku answers, Deepgram speaks the answer. Talk over it to interrupt. What you said and what it answered land in the chat thread.

- The bot (`voice/bot.py`) runs in its own venv, `voice/.venv`, because `pipecat-ai[anthropic]` pins `anthropic<2` and the app pins 2.x. `run.sh` creates the venv and starts the bot on `127.0.0.1:8101`. Its log is `out/voice.log`.
- The browser talks to the app at `/api/voice/ws` (Pipecat WebSocket transport, protobuf frames). The app relays that to the bot, so the UI, voice and webhooks share one origin.
- The bot starts each session with `/api/voice/context`: open items, promises, deadlines and the fax conflict. "What's unresolved?" therefore needs no tool round trip. Its tools call the app: `recall_memory` (Cognee recall, `/api/memory/recall`), `get_open_items` and `schedule_whatsapp_reminder`. The last one only drafts, so Maya still approves.
- **The mic needs HTTPS or localhost.** From a laptop, the easiest route is `ssh -L 8100:localhost:8100 azureuser@<vm>` and then opening `http://localhost:8100`. `scripts/tunnel.sh` gives a public HTTPS URL (Cloudflare quick tunnel) instead. That URL is also what Twilio needs to deliver Ruth's replies.

## WhatsApp reminders

Type or say **"Remind Mom at 7pm to take her evening pills"**. Haiku writes the message to Ruth and works out the time (a rule parser handles "in 5 minutes", "at 7:30", "tonight", "tomorrow at 9am" without it). The draft shows the send time. Approving it schedules it. A background loop sends it through Twilio when it's due and claims each row once, so a message is never sent twice. The Reminders tab lists what's scheduled, with Cancel. A bare "Remind Ruth" still sends the standard nudge at once.

- Twilio Sandbox: Ruth's phone joins with the sandbox code, and must have messaged the sandbox in the last 24 hours, or free-form messages fail with error 63016.
- `WHATSAPP_DETAIL=detailed` (the demo setting) allows medicine names. `minimal` restores the spec's rule: no drug, doctor or condition names on WhatsApp.
- Times are in `CARELOOP_TZ` and use the real clock, not `CARELOOP_TODAY`.

## Your own data

The ••• menu has **Start blank (your own data)** and **Load sample data**. Both clear the record and empty the circle's Cognee datasets (the build checkpoint stays). Starting blank walks you through who you care for, then opens the **People** tab.

- **People** holds the person, medicines (with runout dates), contacts (phone and fax history), prior auths and appeals, promises, the care circle and pasted notes. Everything is editable there.
- **Tell the chat what changed.** A statement such as *"Grandma's metoprolol was refilled today at Walgreens, 90 day supply"* gets a confirm card from `claude-haiku-5-5` that lists each change and what it replaces. Questions still go to the ask agent. A logged call on your own data goes through the same extractor.
- **What changed** (People tab) logs every change from the form, the chat or a call, plus the open items the rules opened or closed. Each entry shows its memory update: the old Cognee card forgotten and the new one remembered. That runs on a background worker (`app/people.py`), so the entry shows "Updating memory" for the few seconds Cognee takes. **In memory now** lists the cards the chat answers from.
- Restart the server (`scripts/restart.sh`) and ask again to see that the answer comes from memory, not from the old session.

Dates still use `CARELOOP_TODAY` (default Dec 15, 2026). Set it to today's date when you test with real dates.

### Several people you care for

Each person cared for has a record of their own: their own database file (`careloop.db` for the first,
`careloop.p2.db`, `careloop.p3.db` ... after) and their own memory datasets, so medicines, doctors,
notes and reminders never mix. Add someone on the People page or in chat ("add a new patient, Ramesh
Reddy, diabetes"). The header switches who's open. A chat message that names someone else ("remind
Arnav at 4pm") goes to their record; if it could be two people, CareLoop asks. Each person can have
their own WhatsApp number (People page); otherwise reminders go to `RUTH_WHATSAPP_TO`.

## The 3-minute demo

1. `./run.sh --seed`: three sources go into three Cognee datasets and the facts go into SQLite. Then run `scripts/restart.sh`: a fresh process with an empty context.
2. Ask **"What's unresolved for Mom?"** The answer lists the two fax numbers, the appeal due Dec 17, the pills running out Dec 19 before a decision (about Dec 22), the missing prior auth and Dana's overdue promise. Every item has a source. **Why?** shows both fax numbers in red, side by side, with their sources and dates.
3. Type **"Draft the re-fax request"**. Approve is blocked (409) until Maya ticks "I checked these numbers". Approving writes the letter PDF and a follow-up `.ics`, and records a promise. **"Remind Ruth"** drafts "Hi Ruth, Maya has a reminder for you." with no health details. Approving it sends it on WhatsApp, or shows the preview.
4. Log the call: *"Dr. Lee's office confirmed 1-800-555-0100 is retired. They re-faxed to 1-800-555-0142 today."* The confirm card shows what each fact replaces. **Looks right, save** supersedes the old facts, forgets their Cognee cards, remembers the new ones, re-runs the rules (the conflict closes) and runs `cognee.improve`. Run `scripts/restart.sh`, then ask **"What's the appeal fax number?"** The answer is 1-800-555-0142 only. 0100 appears only as retired history in Why.
5. Ask **"Why do you require approval?"** It answers from the build decision in `careloop_checkpoints`.
6. Ask **"Can she take half a pill?"** You get the scope reply, not advice.
7. Tap **Talk** and say "What's unresolved for Mom?", then "Remind Mom in two minutes to take her evening pills". Approve the draft, and Ruth's phone gets it two minutes later.

## How it fits together

```
web/  React chat (Chat · Approvals · Reminders · Ruth's view), served from web/dist
  │
app/  FastAPI, one process (uvicorn app.main:app)
  ├─ ask.py      recall first, then Claude + tools: recall_memory, list_open_items (no send tool)
  ├─ scope.py    clinical question? → fixed reply
  ├─ rules.py    six rules over SQLite → open_items (dedupe keys, re-run inserts nothing)
  ├─ facts.py    sourced facts, conflicts, supersede
  ├─ calls.py    log a call → extract → confirm card → supersede + forget/remember + rules
  ├─ actions.py  drafts, the approve gate (409), PDF + .ics + promise, WhatsApp
  ├─ reminders.py "remind Mom at 7pm…" → send time, scheduled_messages, the send loop
  ├─ memory.py   cognee.remember / recall / forget / improve / visualize_graph
  └─ db.py       SQLite: careloop.db
        ▲ HTTP tools            ▲ /api/voice/ws relay
voice/bot.py  Pipecat (own venv): Deepgram STT → Claude Haiku → Deepgram TTS
```

Answers come from Cognee. Every question starts with `cognee.recall` over the circle's datasets. If recall fails, CareLoop says memory is unavailable. If recall finds nothing with evidence, CareLoop says memory has nothing on it. In both cases it doesn't answer. Otherwise Claude answers from the recalled passages and cites them. Any phone number in an answer that recall didn't return is marked `[unverified]`.

Dates come from the rules engine, which is deterministic and reads SQLite. The LLM never computes a date. The SQLite facts table feeds the rules, the approval gate and the Why panel's conflict and history view. It is not an answer source.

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
| GET | /api/scheduled | Scheduled WhatsApp reminders |
| POST | /api/scheduled/{id}/cancel | Cancel one before it's sent |
| POST | /api/memory/recall | `{query}` → Cognee recall over the circle's datasets (voice tool) |
| GET | /api/voice/context | The record voice mode starts each session from |
| WS | /api/voice/ws | Relay to the Pipecat voice bot |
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

MyChart (SMART on FHIR), payer APIs, logins and roles, Postgres with row-level security, the Cognee MCP server, the ontology and multiple agents. All of these are specified in proposal 12.
