#!/usr/bin/env bash
# Proves a backup restores: restores the newest (or the given) archive into a
# temporary directory, starts a second engine on it on a spare loopback port
# and compares its answers with the live engine's.
#   bash ops/backup-verify.sh [ARCHIVE]
set -euo pipefail
LIVE="${LIVE:-http://127.0.0.1:8793}"
PORT="${PORT:-8899}"
BIN="${BIN:-$HOME/.local/libexec/software-factory/factory-engine}"
ARCHIVE="${1:-$(ls -1t "$HOME"/software-factory-backups/factory-data-*.tar.gz | head -1)}"
work="$(mktemp -d)"
cleanup() { [ -n "${pid:-}" ] && kill "$pid" 2>/dev/null; rm -rf "$work"; }
trap cleanup EXIT
bash "$(dirname "$0")/restore.sh" "$ARCHIVE" "$work/data" >/dev/null
"$BIN" -listen "127.0.0.1:$PORT" -data "$work/data/changes" -tasks "$work/data" -scheduler off >"$work/engine.log" 2>&1 &
pid=$!
for _ in $(seq 50); do curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null && break; sleep 0.2; done
failed=0
for path in /api/changes /api/workflows /api/improvements /api/process/logs /api/process/models /api/templates /api/ownership /api/tasks; do
  live="$(curl -sf "$LIVE$path" | sha256sum)"
  restored="$(curl -sf "http://127.0.0.1:$PORT$path" | sha256sum)"
  if [ "$live" = "$restored" ]; then echo "ok    $path"; else echo "DIFF  $path"; failed=1; fi
done
# A workflow card includes its git history: the repository came back whole.
first="$(curl -sf "$LIVE/api/workflows" | python3 -c 'import json,sys; w=json.load(sys.stdin); print(w[0]["id"] if w else "")')"
if [ -n "$first" ]; then
  if [ "$(curl -sf "$LIVE/api/workflows/$first" | sha256sum)" = "$(curl -sf "http://127.0.0.1:$PORT/api/workflows/$first" | sha256sum)" ]; then
    echo "ok    /api/workflows/$first (with git history)"
  else echo "DIFF  /api/workflows/$first"; failed=1; fi
fi
[ "$failed" = 0 ] && echo "backup $ARCHIVE restores and answers like the live engine" || { echo "differences: data changed since the backup, or the backup is incomplete" >&2; exit 1; }
