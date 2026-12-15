#!/usr/bin/env bash
# Write data/sample/checkpoint_approval_gate.md for the careloop_checkpoints dataset.
# With an Entire checkpoint ID:  scripts/checkpoint_excerpt.sh <checkpoint-id>
# Without one, it records the decision commit itself (message + diff stat).
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=data/sample/checkpoint_approval_gate.md
DECISION=$(git log --format=%H --grep='Replace auto-send with an approval gate' -n 1)
FIRST=$(git log --format=%H --grep='draft the re-fax request and send it at once' -n 1)
{
  echo "# CareLoop build decision: the approval gate"
  echo
  if [ -n "${1:-}" ]; then
    echo "Entire checkpoint: $1"
    echo
    echo '```'
    entire checkpoint explain "$1"
    echo '```'
  else
    echo "Entire checkpoint: not yet linked (run: entire session attach <session-id>, then rerun this script with the ID)."
  fi
  echo
  echo "## Decision commit $(git log -1 --format='%h, %ad' --date=format:'%b %d %Y %H:%M' "$DECISION")"
  echo
  git log -1 --format=%B "$DECISION"
  echo "## What it replaced: commit $(git log -1 --format=%h "$FIRST")"
  echo
  git log -1 --format=%B "$FIRST"
  echo "Files changed by the decision:"
  echo
  git show --stat --format= "$DECISION" | sed 's/^/    /'
} > "$OUT"
echo "wrote $OUT"
