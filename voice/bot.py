"""CareLoop voice mode: a Pipecat cascade (Deepgram STT -> Claude -> Deepgram TTS).

Runs in its own venv (voice/.venv) because pipecat-ai[anthropic] pins anthropic<2 and the app
pins anthropic 2.x. The browser connects to the app at /api/voice/ws, which relays to this
process at ws://127.0.0.1:8101/ws. Tools are thin HTTP calls to the CareLoop API, so voice uses
the same memory (Cognee recall), rules engine and approval gate as the chat. The bot can draft
a WhatsApp reminder but never sends anything: Maya approves it in the app.

Run: voice/.venv/bin/python voice/bot.py
"""
from __future__ import annotations

import os
import pathlib

import httpx
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket
from loguru import logger

ROOT = pathlib.Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

from pipecat.frames.frames import LLMRunFrame  # noqa: E402
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.pipeline.worker import PipelineParams, PipelineWorker  # noqa: E402
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair  # noqa: E402
from pipecat.serializers.protobuf import ProtobufFrameSerializer  # noqa: E402
from pipecat.services.anthropic.llm import AnthropicLLMService  # noqa: E402
from pipecat.services.deepgram.stt import DeepgramSTTService  # noqa: E402
from pipecat.services.deepgram.tts import DeepgramTTSService  # noqa: E402
from pipecat.services.llm_service import FunctionCallParams  # noqa: E402
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402

API = os.environ.get("CARELOOP_API", "http://127.0.0.1:8100")
# The app on this machine may serve HTTPS with a self-signed cert (HTTPS=1 in run.sh); trust it for localhost only.
VERIFY = not API.startswith("https://127.0.0.1")
PORT = int(os.environ.get("VOICE_PORT", "8101"))
LLM_MODEL = os.environ.get("CARELOOP_VOICE_MODEL", "claude-haiku-5-5")
STT_MODEL = os.environ.get("CARELOOP_STT_MODEL", "nova-3-general")
TTS_VOICE = os.environ.get("CARELOOP_TTS_VOICE", "aura-2-thalia-en")

VOICE_SYSTEM = """You are CareLoop, a voice assistant for Maya, who cares for her mother Ruth Alvarez (78, "Mom").
You help with medicine logistics only: refills, prior authorizations, appeals, fax numbers, calls,
promises, deadlines and reminders. Never give clinical advice: for doses, whether to take, stop,
split or switch a medicine, side effects or symptoms, say "I can't advise on that. Want me to draft
a question for Dr. Lee's office?"

Your replies are spoken aloud:
- One to three short sentences. No lists, headings, markdown, emojis or reference numbers.
- Say phone and fax numbers digit by digit in groups, like "1, 800, 555, 0142".
- Say dates like "Thursday, December 17th".

Facts:
- The CareLoop record below is current. Use it for what's open, deadlines and fax numbers.
- For anything not in it (what someone said on a call, what a letter says), call recall_memory.
- If two facts disagree, say both and where each came from. Never pick one.
- Dates come from the rules engine in the record. Don't compute dates yourself.

Reminders: when the caregiver asks to remind the person they care for of something (once, every day, or
to change or stop a daily reminder), call schedule_whatsapp_reminder with their words. It only drafts: tell
them when it will go out and that they approve it in the Approvals tab. If it returns ask_user, ask that.
You cannot send anything yourself."""


async def _get(path: str) -> dict | list:
    async with httpx.AsyncClient(base_url=API, timeout=20, verify=VERIFY) as c:
        r = await c.get(path)
        r.raise_for_status()
        return r.json()


async def _post(path: str, body: dict) -> dict:
    async with httpx.AsyncClient(base_url=API, timeout=30, verify=VERIFY) as c:
        r = await c.post(path, json=body)
        r.raise_for_status()
        return r.json()


# ------------------------------------------------------------------ tools (direct functions)
async def recall_memory(params: FunctionCallParams, query: str):
    """Search CareLoop's memory (Cognee) of call notes, the insurance letter, the pill label and fact cards.

    Args:
        query: What to look for, in plain words, e.g. "what did Dana say about the fax number".
    """
    try:
        out = await _post("/api/memory/recall", {"query": query})
        passages = [r["text"][:700] for r in out.get("results", [])[:4]]
        await params.result_callback({"passages": passages} if passages else {"passages": [], "note": "Nothing in memory on that."})
    except Exception as e:
        logger.warning(f"recall_memory failed: {e}")
        await params.result_callback({"error": "Memory is unavailable right now."})


async def get_open_items(params: FunctionCallParams):
    """Refresh what's open right now: urgent items, deadlines, runout dates and promises, from the rules engine."""
    try:
        h = await _get("/api/home")
        await params.result_callback({
            "needs_you": [i["title"] for i in h.get("needs_you", [])],
            "other": [i["title"] for i in h.get("other_items", [])],
            "waiting_on_others": [f"{p['who']}: {p['what']} by {p['due']}" for p in h.get("waiting_on_others", [])],
            "pending_approvals": h.get("pending_actions", 0),
        })
    except Exception as e:
        logger.warning(f"get_open_items failed: {e}")
        await params.result_callback({"error": "CareLoop is unavailable right now."})


async def schedule_whatsapp_reminder(params: FunctionCallParams, request: str):
    """Draft a WhatsApp reminder: once, every day at set times, or a change to or stop of a daily one.
    It is sent only after approval in the app. If the result has ask_user, ask that and call again.

    Args:
        request: Maya's request in her own words, including the time, e.g. "remind Mom at 7pm to take her evening pills".
    """
    try:
        a = await _post("/api/actions", {"kind": "patient_reminder", "request": request})
        if a.get("clarify"):  # unclear time: ask, then call again with the whole request plus the answer
            await params.result_callback({"drafted": False, "ask_user": a["clarify"]})
            return
        await params.result_callback({"drafted": True, "message": a["body"],
                                      "sends": a.get("schedule_text") or a.get("send_at_local") or "right after approval",
                                      "next_step": "It goes out only after approval in the Approvals tab."})
    except Exception as e:
        logger.warning(f"schedule_whatsapp_reminder failed: {e}")
        await params.result_callback({"error": "I couldn't draft that reminder."})


async def careloop_record() -> str:
    try:
        r = await _get("/api/voice/context")
        return r["text"]
    except Exception as e:
        logger.warning(f"voice context unavailable: {e}")
        return "(The CareLoop record is unavailable right now. Use the tools.)"


# ------------------------------------------------------------------ the pipeline
async def run_bot(websocket: WebSocket) -> None:
    transport = FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            add_wav_header=False,
            serializer=ProtobufFrameSerializer(),
            allowed_origins=[],  # the app's relay is the only client; it listens on localhost
        ),
    )
    stt = DeepgramSTTService(api_key=os.environ["DEEPGRAM_API_KEY"], settings=DeepgramSTTService.Settings(model=STT_MODEL, interim_results=True))
    llm = AnthropicLLMService(
        api_key=os.environ["ANTHROPIC_API_KEY"],
        settings=AnthropicLLMService.Settings(model=LLM_MODEL, system_instruction=VOICE_SYSTEM, max_tokens=400, effort="low"),
    )
    tts = DeepgramTTSService(api_key=os.environ["DEEPGRAM_API_KEY"], settings=DeepgramTTSService.Settings(voice=TTS_VOICE))

    context = LLMContext(tools=[recall_memory, get_open_items, schedule_whatsapp_reminder])
    user_agg, assistant_agg = LLMContextAggregatorPair(context)

    pipeline = Pipeline([transport.input(), stt, user_agg, llm, tts, transport.output(), assistant_agg])
    worker = PipelineWorker(pipeline, params=PipelineParams(audio_in_sample_rate=16000, enable_metrics=True,
                                                            enable_usage_metrics=True))
    runner = WorkerRunner(handle_sigint=False)

    @transport.event_handler("on_client_connected")
    async def on_client_connected(_transport, _client):
        record = await careloop_record()
        context.add_message({"role": "developer", "content": "CareLoop record right now:\n" + record})
        context.add_message({"role": "developer", "content": "Greet Maya in one short sentence and ask what she needs."})
        await worker.queue_frames([LLMRunFrame()])

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(_transport, _client):
        await runner.cancel()

    await runner.add_workers(worker)
    await runner.run()


app = FastAPI(title="CareLoop voice")


@app.get("/healthz")
async def healthz():
    return {"ok": True, "deepgram": bool(os.environ.get("DEEPGRAM_API_KEY")),
            "anthropic": bool(os.environ.get("ANTHROPIC_API_KEY")), "model": LLM_MODEL}


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await websocket.accept()
    missing = [k for k in ("DEEPGRAM_API_KEY", "ANTHROPIC_API_KEY") if not os.environ.get(k)]
    if missing:
        logger.warning(f"voice session refused: missing {missing}")
        await websocket.close(code=1011, reason=f"Voice needs {', '.join(missing)} in .env")
        return
    logger.info("voice session start")
    try:
        await run_bot(websocket)
    finally:
        logger.info("voice session end")


if __name__ == "__main__":
    missing = [k for k in ("DEEPGRAM_API_KEY", "ANTHROPIC_API_KEY") if not os.environ.get(k)]
    if missing:
        logger.warning(f"voice: missing {', '.join(missing)} in .env; sessions will fail until set")
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")

