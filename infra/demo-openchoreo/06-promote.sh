#!/bin/sh
# Promotion automation along the `default` DeploymentPipeline (development -> staging -> production):
# pins the release currently running in the source env into the target env's ReleaseBinding
# (same thing the console's "Promote" button does). Usage: ./06-promote.sh [staging|production] [components...]
K="docker exec -i k3d-openchoreo-server-0 kubectl"
TARGET=${1:-staging}; shift 2>/dev/null
case $TARGET in staging) SRC=development;; production) SRC=staging;; *) echo "target must be staging|production"; exit 1;; esac
COMPS=${*:-"snip-api snip-analytics snip-web greeter alert-inbox"}
for c in $COMPS; do
  rel=$($K get releasebinding $c-$SRC -o jsonpath='{.spec.releaseName}' 2>/dev/null)
  [ -z "$rel" ] && { echo "skip $c: no release in $SRC"; continue; }
  over=""
  case $c in snip-api|snip-analytics)
    host=$($K get resourcereleasebinding snip-cache-$TARGET -o jsonpath='{.status.outputs[?(@.name=="host")].value}')
    over=",\"workloadOverrides\":{\"container\":{\"env\":[{\"key\":\"REDIS_ADDR\",\"value\":\"$host:6379\"}]}}";;
  esac
  printf '{"apiVersion":"openchoreo.dev/v1alpha1","kind":"ReleaseBinding","metadata":{"name":"%s-%s","namespace":"default"},"spec":{"environment":"%s","owner":{"projectName":"ai-pdlc-showcase","componentName":"%s"},"releaseName":"%s","state":"Active"%s}}' \
    "$c" "$TARGET" "$TARGET" "$c" "$rel" "$over" | $K apply -f -
  echo "  $c: $SRC -> $TARGET @ $rel"
done
