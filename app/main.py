"""CareLoop API (FastAPI, one process). Run: uvicorn app.main:app --port 8100

One circle (c_demo), no login: Maya is the user. Approve shows a confirm dialog in the UI.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import re
from contextlib import asynccontextmanager
from datetime import date

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import actions, ask, calls, config, db, facts, memory, people, persons, reminders, router, rules, whatsapp

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("careloop")

# A new id each time the server starts. The UI keeps its chat in the browser and clears it when this
# changes, so a restart is a fresh session: the chat starts empty and answers come back from memory.
BOOT_ID = __import__("uuid").uuid4().hex[:12]



@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    persons.ensure()
    for pid in persons.ids():  # bring every person's file up to date
        with persons.using(pid):
            db.init()
    log.info("CareLoop up. memory=%s ask_model=%s today=%s", memory.get().name, config.ASK_MODEL, config.TODAY)
    sender = asyncio.create_task(reminders.loop())  # sends approved WhatsApp reminders when due
    yield
    sender.cancel()


app = FastAPI(title="CareLoop", version="0.1.0", docs_url="/api/docs", openapi_url="/api/openapi.json", lifespan=lifespan)


class PersonScope:
    """X-CareLoop-Person: p2 makes a request work on that person's record. Without it, the person open."""

    def __init__(self, inner) -> None:
        self.inner = inner

    async def __call__(self, scope, receive, send):
        pid = None
        if scope["type"] == "http":
            pid = dict(scope.get("headers") or []).get(b"x-careloop-person", b"").decode()[:12]
        if pid and pid in persons.ids():
            with persons.using(pid):
                await self.inner(scope, receive, send)
        else:
            await self.inner(scope, receive, send)


app.add_middleware(PersonScope)


def _about(text: str):
    """The person a chat message is about: the one it names, else the one this request is for.
    Raises _Clarify when it could be two people."""
    pid, question = persons.target(text or "")
    if question:
        raise _Clarify(question)
    return persons.using(pid or persons.current_id())


class _Clarify(Exception):
    pass


def _with_person(res):
    if isinstance(res, dict) and "person" not in res:
        res["person"] = persons.info()
    return res


# ---------------------------------------------------------------- models
class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    about: str | None = Field(default=None, pattern="^(build)$")


class CallIn(BaseModel):
    contact: str = Field(default="Call", max_length=120)
    text: str = Field(min_length=3, max_length=2000)


class ConfirmIn(BaseModel):
    accept: list[int] | None = None


class ActionIn(BaseModel):
    kind: str = Field(pattern="^(refax_request|patient_reminder)$")
    open_item_id: int | None = None
    request: str | None = Field(default=None, max_length=600)  # "remind Mom at 7pm to ..." (patient_reminder)


class ApproveIn(BaseModel):
    checked_numbers: bool = False


class RejectIn(BaseModel):
    reason: str = Field(default="Not needed", max_length=500)


class ReminderPatch(BaseModel):
    done: bool


class RecallIn(BaseModel):
    query: str = Field(min_length=1, max_length=500)


class ChangesIn(BaseModel):
    ops: list[dict] = Field(min_length=1, max_length=50)
    source: str = Field(default="form", pattern="^(form|onboarding)$")


class ProposeIn(BaseModel):
    text: str = Field(min_length=2, max_length=2000)


class RouteIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


class ScheduleIn(BaseModel):
    times: list[str] = Field(min_length=1, max_length=8)


class ResetIn(BaseModel):
    mode: str = Field(pattern="^(blank|sample)$")


# ---------------------------------------------------------------- home
def _promise_view(p: dict) -> dict:
    return {"id": p["id"], "who": p["made_by"], "what": p["what"], "due": p["due"], "ref": p["ref"],
            "overdue": rules.d(p["due"]) < config.TODAY, "source": p["source"]}


@app.get("/api/home")
def home():
    items = rules.open_items()
    circle = db.one("SELECT * FROM circles WHERE id=?", [config.CIRCLE_ID]) or {}
    meds = rules._meds()
    appeals = db.rows("SELECT * FROM appeals WHERE circle_id=? AND status='not_filed'", [config.CIRCLE_ID])
    coming = [{"kind": "runout", "title": f"{m['name'].capitalize()} runs out {rules.fmt(rules.runout(m))}",
               "date": rules.runout(m).isoformat(), "days": (rules.runout(m) - config.TODAY).days,
               "explain": f"filled {rules.fmt(rules.d(m['last_fill']))} + {m['days_supply']} days"} for m in meds]
    coming += [{"kind": "deadline", "title": f"Appeal due {rules.fmt(rules.d(a['deadline']))}", "date": a["deadline"],
                "days": (rules.d(a["deadline"]) - config.TODAY).days, "explain": a["source"]} for a in appeals]
    coming.sort(key=lambda x: x["date"])
    promises = db.rows("SELECT * FROM promises WHERE circle_id=? AND status='open' ORDER BY due", [config.CIRCLE_ID])
    members = db.rows("SELECT id, name, role, relation, status FROM members WHERE circle_id=? AND status='active'", [config.CIRCLE_ID])
    return {
        "today": config.TODAY.isoformat(),
        "circle": circle,
        "members": members,
        "needs_you": [i for i in items if i["severity"] in ("urgent", "high")],
        "other_items": [i for i in items if i["severity"] not in ("urgent", "high")],
        "waiting_on_others": [_promise_view(p) for p in promises],
        "coming_up": coming[:3],
        "pending_actions": len(actions.list_actions("pending")),
        "memory": memory.get().name,
        "boot": BOOT_ID,
        "person": persons.info(),
        "persons": persons.everyone(),
    }


@app.get("/api/open-items/{item_id}")
def open_item(item_id: int):
    i = db.one("SELECT * FROM open_items WHERE id=?", [item_id])
    if not i:
        raise HTTPException(404, "No such item")
    i["rule_inputs"] = db.unj(i["rule_inputs"], {})
    ev = db.unj(i["evidence"], [])
    i["evidence"] = []
    for e in ev:
        f = facts.get(e) if isinstance(e, str) else None
        if f:
            i["evidence"].append({"fact_id": f["id"], "statement": facts.describe(f), "source": f["source_label"],
                                  "date": rules.fmt(rules.d(f["observed"])), "status": f["status"]})
        else:
            i["evidence"].append({"source": e})
    i["can_draft"] = i["kind"] in ("fact_conflict", "refill_blocked_by_pa", "appeal_deadline", "deadline_collision")
    return i


@app.post("/api/open-items/{item_id}/done")
def open_item_done(item_id: int):
    with db.tx() as c:
        n = c.execute("UPDATE open_items SET status='done', resolved_at=? WHERE id=? AND status='open'", [db.now(), item_id]).rowcount
        row = c.execute("SELECT kind, dedupe_key FROM open_items WHERE id=?", [item_id]).fetchone()
        if row and row["kind"] == "promise_overdue":  # done = the promise is settled
            c.execute("UPDATE promises SET status='done' WHERE id=?", [row["dedupe_key"].split(":", 1)[1]])
    if not n:
        raise HTTPException(404, "No open item with that id")
    return {"ok": True}


# ---------------------------------------------------------------- ask + why
@app.post("/api/ask")
def post_ask(body: AskIn):
    try:
        with _about(body.question):
            return _with_person(ask.ask(body.question, body.about))
    except _Clarify as q:
        return {"clarify": str(q)}


@app.get("/api/answers/{answer_id}/why")
def get_why(answer_id: int):
    try:
        return ask.why(answer_id)
    except KeyError:
        raise HTTPException(404, "No such answer")


@app.get("/api/memory/graph", response_class=HTMLResponse)
def memory_graph(dataset: str = "careloop_calls"):
    if dataset not in memory.DATASETS:
        raise HTTPException(404, "No such dataset")
    return HTMLResponse(memory.graph_html(dataset), headers={"Content-Security-Policy": "frame-ancestors 'self'"})


@app.post("/api/memory/improve")
def memory_improve():
    return {"improved": memory.improve(), "backend": memory.get().name}


@app.post("/api/memory/recall")
def memory_recall(body: RecallIn):
    """Runtime Cognee recall over the circle's datasets (used by voice mode's recall_memory tool)."""
    results = memory.recall(body.query, memory.CIRCLE_DATASETS)
    return {"backend": memory.get().name, "results": [{"dataset": r.get("dataset"), "text": r["text"]} for r in results[:6]]}


@app.get("/api/memory/status")
def memory_status():
    log_rows = db.rows("SELECT op, dataset, detail, created_at FROM memory_log ORDER BY id DESC LIMIT 20")
    return {"backend": memory.get().name, "stats": memory.get().stats(), "recent": log_rows}


# ---------------------------------------------------------------- calls
@app.post("/api/calls")
def post_call(body: CallIn):
    try:
        with _about(f"{body.contact} {body.text}"):
            return _with_person(calls.log_call(body.contact, body.text))
    except _Clarify as q:
        return {"clarify": str(q)}


@app.post("/api/calls/{call_id}/confirm")
def confirm_call(call_id: int, body: ConfirmIn | None = None):
    try:
        return calls.confirm(call_id, body.accept if body else None)
    except KeyError:
        raise HTTPException(404, "No such call")
    except ValueError as e:
        raise HTTPException(409, str(e))


# ---------------------------------------------------------------- actions
@app.get("/api/actions")
def get_actions(status: str | None = None):
    if status and status not in ("pending", "approved", "rejected"):
        raise HTTPException(422, "status must be pending, approved or rejected")
    return actions.list_actions(status)


@app.post("/api/actions")
def post_action(body: ActionIn):
    try:
        with _about(body.request or ""):
            return _with_person(actions.draft(body.kind, body.open_item_id, body.request))
    except _Clarify as q:
        return {"clarify": str(q), "request": body.request}
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/actions/{action_id}/approve")
def approve_action(action_id: int, body: ApproveIn):
    try:
        return actions.approve(action_id, body.checked_numbers)
    except actions.GateError as e:
        return JSONResponse(status_code=409, content={"detail": str(e), "numbers": [facts.pretty_phone(n) for n in e.numbers]})
    except KeyError:
        raise HTTPException(404, "No such action")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/actions/{action_id}/reject")
def reject_action(action_id: int, body: RejectIn):
    try:
        return actions.reject(action_id, body.reason)
    except KeyError:
        raise HTTPException(404, "No such action")
    except ValueError as e:
        raise HTTPException(409, str(e))


FILE_RE = re.compile(r"^(refax_\d+\.pdf|followup_\d+\.ics)$")


@app.get("/api/files/{name}")
def get_file(name: str):
    if not FILE_RE.match(name):  # names from a fixed folder only
        raise HTTPException(404, "No such file")
    files = {p.name: p for p in config.OUT_DIR.glob("*") if p.is_file() and FILE_RE.match(p.name)}
    path = files.get(name)
    if path is None:
        raise HTTPException(404, "No such file")
    media = "application/pdf" if path.suffix == ".pdf" else "text/calendar"
    return FileResponse(path, media_type=media, filename=path.name)


# ---------------------------------------------------------------- reminders and messages
@app.get("/api/reminders")
def get_reminders():
    return db.rows("SELECT * FROM reminders WHERE circle_id=? ORDER BY done, due", [config.CIRCLE_ID])


@app.patch("/api/reminders/{reminder_id}")
def patch_reminder(reminder_id: int, body: ReminderPatch):
    with db.tx() as c:
        n = c.execute("UPDATE reminders SET done=? WHERE id=?", [int(body.done), reminder_id]).rowcount
    if not n:
        raise HTTPException(404, "No such reminder")
    return {"ok": True}


@app.get("/api/scheduled")
def get_scheduled():
    return reminders.list_scheduled()


@app.post("/api/scheduled/{scheduled_id}/send-now")
def send_scheduled_now(scheduled_id: int):
    if not reminders.send_now(scheduled_id):
        raise HTTPException(409, "Only a scheduled message can be sent now")
    return db.one("SELECT id, status, error FROM scheduled_messages WHERE id=?", [scheduled_id])


@app.get("/api/schedules")
def get_schedules():
    """Daily WhatsApp reminders that are on."""
    return reminders.list_schedules()


@app.patch("/api/schedules/{schedule_id}")
def patch_schedule(schedule_id: int, body: ScheduleIn):
    """Change a daily reminder's times from the Reminders page (the page edit is the approval)."""
    try:
        return reminders.update_schedule(schedule_id, body.times)
    except KeyError:
        raise HTTPException(404, "No such daily reminder")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/api/schedules/{schedule_id}/cancel")
def cancel_schedule(schedule_id: int):
    if not reminders.cancel_schedule(schedule_id):
        raise HTTPException(404, "No active daily reminder with that id")
    return {"ok": True}


@app.post("/api/route")
def post_route(body: RouteIn):
    """Which flow a chat message belongs to (question, update, reminder, call, refax); null without Claude."""
    return router.route(body.text)


@app.post("/api/scheduled/{scheduled_id}/cancel")
def cancel_scheduled(scheduled_id: int):
    if not reminders.cancel(scheduled_id):
        raise HTTPException(409, "Only a scheduled message can be cancelled")
    return {"ok": True}


@app.get("/api/messages")
def get_messages():
    return {"configured": whatsapp.configured(), "thread": whatsapp.thread()}


def _twilio_signature_ok(request: Request, params: dict[str, str]) -> bool:
    if not config.TWILIO_AUTH_TOKEN:
        return False
    url = (config.PUBLIC_BASE_URL.rstrip("/") + request.url.path) if config.PUBLIC_BASE_URL else str(request.url)
    payload = url + "".join(k + params[k] for k in sorted(params))
    expected = base64.b64encode(hmac.new(config.TWILIO_AUTH_TOKEN.encode(), payload.encode(), hashlib.sha1).digest()).decode()
    return hmac.compare_digest(expected, request.headers.get("X-Twilio-Signature", ""))


@app.post("/api/webhooks/twilio")
async def twilio_webhook(request: Request):
    form = await request.form()
    params = {k: str(v) for k, v in form.items()}
    if not _twilio_signature_ok(request, params):  # verify first, store nothing otherwise
        raise HTTPException(403, "Bad signature")
    sender = params.get("From", "").replace("whatsapp:", "")
    pid = next((p["id"] for p in persons.everyone() if p["whatsapp"] and p["whatsapp"] == sender), persons.active_id())
    with persons.using(pid):  # a reply goes to the record of the person who sent it
        whatsapp.record_reply(params.get("From", ""), params.get("Body", ""), params.get("MessageSid"))
    return Response("<Response></Response>", media_type="application/xml")


# ---------------------------------------------------------------- people and your own data
@app.get("/api/people")
def get_people():
    return people.view()


@app.post("/api/people/changes")
def post_people_changes(body: ChangesIn):
    for op in body.ops:
        if op.get("op") not in people.OPS:
            raise HTTPException(422, f"Unknown change {op.get('op')!r}")
    res = people.apply(body.ops, body.source)
    if res["errors"] and not res["changes"]:
        raise HTTPException(422, "; ".join(e["error"] for e in res["errors"]))
    return res


@app.post("/api/updates/propose")
def post_propose(body: ProposeIn):
    """A chat message that tells CareLoop something: the changes it would make, for confirmation."""
    try:
        with _about(body.text):
            return _with_person(people.propose(body.text))
    except _Clarify as q:
        return {"id": None, "text": body.text, "changes": [], "status": "blocked", "notice": str(q)}


@app.post("/api/updates/{proposal_id}/confirm")
def post_confirm_update(proposal_id: int, body: ConfirmIn | None = None):
    try:
        return people.confirm(proposal_id, body.accept if body else None)
    except KeyError:
        raise HTTPException(404, "No such update")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/updates/{proposal_id}/discard")
def post_discard_update(proposal_id: int):
    people.discard(proposal_id)
    return {"ok": True}


class PersonIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


@app.get("/api/persons")
def get_persons():
    """Everyone you care for, and which one is open."""
    return persons.everyone()


@app.post("/api/persons")
def post_person(body: PersonIn):
    """Add a person you care for, with a record of their own, and open it."""
    pid = persons.create(body.name)
    persons.activate(pid)
    return persons.info(pid)


@app.post("/api/persons/{pid}/open")
def open_person(pid: str):
    try:
        persons.activate(pid)
    except KeyError:
        raise HTTPException(404, "No such person")
    return persons.info(pid)


@app.delete("/api/persons/{pid}")
def delete_person(pid: str):
    try:
        persons.remove(pid)
    except KeyError:
        raise HTTPException(404, "No such person")
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"ok": True, "open": persons.active_id()}


@app.post("/api/reset")
def post_reset(body: ResetIn):
    """Start blank (your own data) or reload the sample. Clears the record and its Cognee memory."""
    return people.reset_blank() if body.mode == "blank" else people.reset_sample()


# ---------------------------------------------------------------- voice mode
@app.get("/api/voice/context")
def voice_context():
    """The record voice mode starts from: open items, promises, coming up, fax facts and conflicts."""
    h = home()
    lines = [f"Today is {rules.fmt(config.TODAY)}, {config.TODAY.year}. Patient: {people.who_line()}."]
    lines.append("Open items (from the rules engine):")
    lines += [f"- [{i['severity']}] {i['title']}" for i in h["needs_you"] + h["other_items"]] or ["- none"]
    lines.append("Waiting on others:")
    lines += [f"- {p['who']}: {p['what']}, due {rules.fmt(rules.d(p['due']))}{' (overdue)' if p['overdue'] else ''}"
              for p in h["waiting_on_others"]] or ["- none"]
    lines.append("Coming up:")
    lines += [f"- {c['title']} ({c['explain']})" for c in h["coming_up"]] or ["- none"]
    lines.append("Current facts:")
    lines += [f"- {facts.describe(f)} (source: {f['source_label']}, {rules.fmt(rules.d(f['observed']))})" for f in facts.current()]
    for c in facts.conflicts():
        vals = " vs ".join(f"{facts.pretty_phone(f['value'])} ({f['source_label']})" for f in c["facts"])
        lines.append(f"CONFLICT, do not pick one: {facts.PREDICATE_NAMES.get(c['predicate'], c['predicate'])} for "
                     f"{facts.subject_name(c['subject'])}: {vals}")
    lines.append(f"Drafts waiting for {people.profile()['owner_first']}'s approval: {h['pending_actions']}")
    return {"text": "\n".join(lines)}


@app.websocket("/api/voice/ws")
async def voice_ws(client: WebSocket):
    """Relay the browser to the Pipecat bot (voice/bot.py), so UI, voice and webhooks share one origin."""
    import websockets

    await client.accept()
    try:
        upstream = await websockets.connect(config.VOICE_URL, max_size=None, open_timeout=5)
    except Exception as e:
        log.warning("voice bot unreachable at %s: %s", config.VOICE_URL, e)
        await client.close(code=1011, reason="Voice service is not running")
        return

    async def up():
        while True:
            msg = await client.receive()
            if msg["type"] == "websocket.disconnect":
                return
            if msg.get("bytes") is not None:
                await upstream.send(msg["bytes"])
            elif msg.get("text") is not None:
                await upstream.send(msg["text"])

    async def down():
        async for data in upstream:
            if isinstance(data, bytes):
                await client.send_bytes(data)
            else:
                await client.send_text(data)

    tasks = [asyncio.create_task(up()), asyncio.create_task(down())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except WebSocketDisconnect:
        pass
    finally:
        for t in tasks:
            t.cancel()
        await upstream.close()
        try:
            await client.close()
        except RuntimeError:
            pass


def _voice_up() -> bool:
    import urllib.request

    url = config.VOICE_URL.replace("ws://", "http://").replace("wss://", "https://").rsplit("/", 1)[0] + "/healthz"
    try:
        with urllib.request.urlopen(url, timeout=1) as r:  # noqa: S310 (fixed localhost URL from config)
            return r.status == 200
    except Exception:
        return False


# ---------------------------------------------------------------- health
@app.get("/healthz")
def healthz():
    try:
        m = memory.get()
        m.stats()
        mem_ok = True
    except Exception as e:  # report, don't crash
        log.warning("memory check failed: %s", e)
        mem_ok = False
    return {"ok": True, "memory": memory.get().name, "memory_reachable": mem_ok,
            "anthropic": config.anthropic_configured(), "whatsapp": whatsapp.configured(), "voice": _voice_up(),
            "today": config.TODAY.isoformat(), "date": date.today().isoformat()}


# ---------------------------------------------------------------- web UI (built React app)
WEB = config.ROOT / "web" / "dist"
if WEB.exists():
    # Built assets are served by StaticFiles (it refuses paths outside the folder);
    # every other path gets index.html, so the request path never touches the filesystem.
    app.mount("/assets", StaticFiles(directory=WEB / "assets"), name="assets")
    INDEX = WEB / "index.html"

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(404)
        return FileResponse(INDEX)
