#!/usr/bin/env bash
# Start CareLoop: build the web app if needed, then serve API + UI on one port.
#   ./run.sh            # serve on 8100 (seeds once if careloop.db is missing)
#   ./run.sh --seed     # wipe and re-seed first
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
exec $PY -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
