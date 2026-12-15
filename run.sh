#!/usr/bin/env bash
# Start CareLoop: build the web app if needed, start the voice bot, then serve API + UI on one port.
#   ./run.sh            # serve on 8100 (seeds once if careloop.db is missing)
#   ./run.sh --seed     # wipe and re-seed first
# Voice mode needs DEEPGRAM_API_KEY and ANTHROPIC_API_KEY in .env, and HTTPS for the mic
# (scripts/tunnel.sh). Set VOICE=0 to skip the voice bot.
set -euo pipefail
cd "$(dirname "$0")"
PORT="${PORT:-8100}"
PY=.venv/bin/python
if [ ! -d web/dist ] || [ web/src -nt web/dist ]; then
  (cd web && npm install --no-audit --no-fund >/dev/null && npm run build >/dev/null)
fi
if [ "${1:-}" = "--seed" ] || [ ! -f careloop.db ]; then
  $PY seed.py
fi
if [ "${VOICE:-1}" = "1" ]; then
  # Own venv: pipecat-ai[anthropic] pins anthropic<2, the app pins anthropic 2.x.
  if [ ! -x voice/.venv/bin/python ]; then
    python3.12 -m venv voice/.venv && voice/.venv/bin/pip install -q -r voice/requirements.txt
  fi
  pkill -f "voice/bot.py" 2>/dev/null || true
  CARELOOP_API="http://127.0.0.1:$PORT" nohup voice/.venv/bin/python voice/bot.py > out/voice.log 2>&1 &
  echo "voice bot started (log: out/voice.log)"
fi
exec $PY -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
