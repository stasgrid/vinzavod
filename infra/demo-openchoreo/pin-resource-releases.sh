#!/bin/sh
# Pin every ai-pdlc-showcase ResourceReleaseBinding to its Resource's latest ResourceRelease
# (equivalent of `occ resource promote`).
K="docker exec -i k3d-openchoreo-server-0 kubectl"
for r in snip-db snip-cache snip-events; do
  rel=$($K get resource $r -o jsonpath='{.status.latestRelease.name}')
  for e in development staging production; do $K get resourcereleasebinding $r-$e >/dev/null 2>&1 || continue
    $K patch resourcereleasebinding $r-$e --type merge -p "{\"spec\":{\"resourceRelease\":\"$rel\"}}"
  done
done
