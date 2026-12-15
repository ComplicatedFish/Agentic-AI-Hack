#!/usr/bin/env bash
# Kill the running CareLoop process and start a fresh one (the restart on stage).
# Memory lives on disk (.cognee_data or .memory_local) and in careloop.db, so it survives.
set -euo pipefail
cd "$(dirname "$0")/.."
PIDFILE=out/server.pid
mkdir -p out
if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  kill "$(cat "$PIDFILE")"
  while kill -0 "$(cat "$PIDFILE")" 2>/dev/null; do sleep 0.2; done
  echo "stopped $(cat "$PIDFILE")"
fi
nohup setsid ./run.sh "$@" > out/server.log 2>&1 &
echo $! > "$PIDFILE"
for _ in $(seq 1 50); do
  curl -sf "localhost:${PORT:-8100}/healthz" >/dev/null && break
  sleep 0.3
done
echo "started $(cat "$PIDFILE"): $(curl -s "localhost:${PORT:-8100}/healthz")"
