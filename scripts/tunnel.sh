#!/usr/bin/env bash
# Public HTTPS URL for CareLoop: the browser mic needs HTTPS, and Twilio needs a webhook URL.
# Uses a Cloudflare quick tunnel (no account). Prints the URL; then:
#   1. put it in .env as PUBLIC_BASE_URL and restart ./run.sh (Twilio signature checks use it)
#   2. Twilio console > WhatsApp Sandbox > "When a message comes in": <URL>/api/webhooks/twilio
set -euo pipefail
PORT="${PORT:-8100}"
BIN="$HOME/.local/bin/cloudflared"
if ! command -v cloudflared >/dev/null && [ ! -x "$BIN" ]; then
  mkdir -p "$HOME/.local/bin"
  curl -fsSL -o "$BIN" https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64
  chmod +x "$BIN"
fi
CF="$(command -v cloudflared || echo "$BIN")"
exec "$CF" tunnel --no-autoupdate --url "http://localhost:$PORT"
