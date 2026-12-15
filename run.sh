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
  # Cognee's graph DB takes a single-process file lock: a running CareLoop server makes seed fail
  # with "Could not set lock on file ... .lbug". Stop it first.
  if pkill -f "uvicorn app.main:app" 2>/dev/null; then
    echo "stopped the running CareLoop server so seed can open Cognee's graph DB"
    while pgrep -f "uvicorn app.main:app" >/dev/null; do sleep 0.3; done
  fi
  $PY seed.py
fi
if [ "${VOICE:-1}" = "1" ]; then
  # Own venv: pipecat-ai[anthropic] pins anthropic<2, the app pins anthropic 2.x.
  if [ ! -x voice/.venv/bin/python ]; then
    python3.12 -m venv voice/.venv && voice/.venv/bin/pip install -q -r voice/requirements.txt
  fi
  pkill -f "voice/bot.py" 2>/dev/null || true
  SCHEME=http; [ "${HTTPS:-0}" = "1" ] && SCHEME=https
  CARELOOP_API="$SCHEME://127.0.0.1:$PORT" nohup voice/.venv/bin/python voice/bot.py > out/voice.log 2>&1 &
  echo "voice bot started (log: out/voice.log)"
fi
# HTTPS=1 serves over TLS with out/tls/{cert,key}.pem (self-signed is fine): browsers allow the mic only on HTTPS.
TLS=()
if [ "${HTTPS:-0}" = "1" ]; then
  if [ ! -f out/tls/cert.pem ]; then
    mkdir -p out/tls
    IP="$(curl -s --max-time 3 ifconfig.me || echo 127.0.0.1)"
    openssl req -x509 -newkey rsa:2048 -nodes -days 7 -keyout out/tls/key.pem -out out/tls/cert.pem \
      -subj "/CN=careloop-demo" -addext "subjectAltName=IP:$IP,DNS:localhost" 2>/dev/null
  fi
  TLS=(--ssl-certfile out/tls/cert.pem --ssl-keyfile out/tls/key.pem)
fi
exec $PY -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT" "${TLS[@]}"
