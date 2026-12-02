#!/usr/bin/env bash
# Restores a backup made by ops/backup.sh into an empty directory; point the
# engines at it (-data DIR/changes, -tasks DIR) or move it in place while
# they are stopped.
#   bash ops/restore.sh ARCHIVE TARGET_DIR
set -euo pipefail
ARCHIVE="${1:?archive}"
TARGET="${2:?target directory}"
if [ -f "$ARCHIVE.sha256" ]; then
  # The checksum file names the archive without a directory.
  (cd "$(dirname "$ARCHIVE")" && sha256sum --check --quiet "$(basename "$ARCHIVE").sha256")
elif [ "${ALLOW_UNVERIFIED:-}" != 1 ]; then
  echo "no checksum file $ARCHIVE.sha256 (ALLOW_UNVERIFIED=1 to restore anyway)" >&2
  exit 1
fi
if [ -e "$TARGET" ] && [ -n "$(ls -A "$TARGET" 2>/dev/null)" ]; then
  echo "refusing to restore into a non-empty directory: $TARGET" >&2
  exit 1
fi
umask 077
mkdir -p "$TARGET"
tar --extract --gzip --file "$ARCHIVE" -C "$TARGET" --strip-components=1 --no-same-owner
echo "restored into $TARGET"
