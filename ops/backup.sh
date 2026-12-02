#!/usr/bin/env bash
# Backs up the factory's data directory (the center: change records, rules
# repository, process logs and models, workflows with their git history,
# executions, MCP keys, ownership; the Python engine's tasks) into a
# timestamped archive readable only by its owner. Keeps the newest $KEEP.
#   bash ops/backup.sh [DATA_DIR] [BACKUP_DIR]
# Files are written atomically by the engines, so a running system gives a
# usable copy; stop the engines first for a guaranteed point-in-time copy.
# The archive contains secrets (secrets.env, webhook tokens, MCP key hashes):
# store it like a secret.
set -euo pipefail
DATA="${1:-$HOME/software-factory/data}"
TARGET="${2:-$HOME/software-factory-backups}"
KEEP="${KEEP:-14}"
[ -d "$DATA" ] || { echo "no data directory: $DATA" >&2; exit 1; }
umask 077
mkdir -p "$TARGET"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
archive="$TARGET/factory-data-$stamp.tar.gz"
tmp="$archive.partial"
# Worktrees of running tasks are rebuilt from the repositories; caches are not data.
tar --create --gzip --file "$tmp" \
  --exclude='*/worktrees/*' --exclude='*.tmp' --exclude='*.partial' \
  -C "$(dirname "$DATA")" "$(basename "$DATA")"
gzip --test "$tmp"
mv "$tmp" "$archive"
(cd "$TARGET" && sha256sum "$(basename "$archive")" > "$(basename "$archive").sha256")
echo "$archive ($(du -h "$archive" | cut -f1))"
# Retention: the newest $KEEP archives stay.
ls -1t "$TARGET"/factory-data-*.tar.gz 2>/dev/null | tail -n +"$((KEEP + 1))" | while read -r old; do
  rm -f "$old" "$old.sha256"
done
