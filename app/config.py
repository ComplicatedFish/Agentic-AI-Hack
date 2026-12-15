"""Settings, read once from the environment (.env is loaded first)."""
from __future__ import annotations

import os
import pathlib
from datetime import date

from dotenv import load_dotenv

ROOT = pathlib.Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# dlt (used by cognee) defaults to orjson, which has unfixed heap-overflow bugs
# (SNYK-PYTHON-ORJSON-24169316, -24223713). Must be set before cognee is imported.
os.environ.setdefault("DLT_USE_JSON", "simplejson")
# Keep Cognee's databases in the repo folder so memory survives restarts.
os.environ.setdefault("DATA_ROOT_DIRECTORY", str(ROOT / ".cognee_data"))
os.environ.setdefault("SYSTEM_ROOT_DIRECTORY", str(ROOT / ".cognee_system"))

SAMPLE_DIR = ROOT / "data" / "sample"
OUT_DIR = ROOT / "out"
DB_PATH = pathlib.Path(os.environ.get("CARELOOP_DB", ROOT / "careloop.db"))
CIRCLE_ID = "c_demo"

# The demo is written for Tue Dec 15, 2026. Override with CARELOOP_TODAY=YYYY-MM-DD.
TODAY = date.fromisoformat(os.environ.get("CARELOOP_TODAY", "2026-12-15"))

# Memory backend: "cognee" (needs LLM_API_KEY for cognify), "local" (offline stand-in
# with the same interface), or "auto" (cognee when an LLM key is configured).
MEMORY_BACKEND = os.environ.get("MEMORY_BACKEND", "auto").lower()

# Claude models named in proposal 13: Sonnet for the ask agent, Haiku for the
# extractor and the scope check.
ASK_MODEL = os.environ.get("CARELOOP_ASK_MODEL", "claude-sonnet-5-5")
FAST_MODEL = os.environ.get("CARELOOP_FAST_MODEL", "claude-haiku-5-5")

DEMO_MODE = os.environ.get("DEMO_MODE", "false").lower() == "true"

TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")
TWILIO_WHATSAPP_FROM = os.environ.get("TWILIO_WHATSAPP_FROM", "")  # e.g. +14155238886 (sandbox)
RUTH_WHATSAPP_TO = os.environ.get("RUTH_WHATSAPP_TO", "")  # Ruth's test phone, E.164
# Twilio WhatsApp trial ("Tryout") senders only accept approved templates. When a free-form send is
# refused with "ContentSid Required", CareLoop sends this template instead (no variables).
TWILIO_CONTENT_SID = os.environ.get("TWILIO_CONTENT_SID", "")
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "")  # for Twilio signature checks
# "minimal" keeps drug, doctor and condition names off WhatsApp (the spec's default);
# "detailed" allows them (chosen for the demo).
WHATSAPP_DETAIL = os.environ.get("WHATSAPP_DETAIL", "detailed").lower()
# Ruth's timezone: "at 7pm" means 7 PM here. Reminders use the real clock, not CARELOOP_TODAY.
CARELOOP_TZ = os.environ.get("CARELOOP_TZ", "America/Los_Angeles")

# Voice mode: a Pipecat bot in its own process (voice/bot.py); the app relays the browser to it.
DEEPGRAM_API_KEY = os.environ.get("DEEPGRAM_API_KEY", "")
VOICE_URL = os.environ.get("VOICE_URL", "ws://127.0.0.1:8101/ws")


def anthropic_configured() -> bool:
    """True when the Anthropic SDK can find credentials (key, token or an `ant` profile)."""
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return (pathlib.Path.home() / ".config" / "anthropic").exists()


def cognee_configured() -> bool:
    if MEMORY_BACKEND == "cognee":
        return True
    if MEMORY_BACKEND == "local":
        return False
    return bool(os.environ.get("LLM_API_KEY"))
