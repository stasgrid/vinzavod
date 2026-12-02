#!/bin/sh
# Re-create the whole ai-pdlc-showcase from scratch (idempotent). Run 00-network-fix.sh first after a node restart.
set -e; cd "$(dirname "$0")"
K="docker exec -i k3d-openchoreo-server-0 kubectl"
$K apply -f - < 02-build-from-git.yaml            # project + git-built components (dockerfile-builder, autoDeploy)
$K apply -f - < 01-project-bindings.yaml          # project namespaces in dev/staging/prod
$K apply -f - < 03-resources.yaml                 # Postgres / Valkey / NATS (dev)
$K apply -f - < 03b-resources-staging-prod.yaml   # ... staging + prod
./pin-resource-releases.sh
$K apply -f - < 04-workloads-and-wiring.yaml      # endpoints + dependency graph
$K apply -f - < 05-alerts-and-observability.yaml  # alert-inbox + notification channels + netpol
$K apply -f - < 07-traffic-generator.yaml         # synthetic users (then set schedule */2 in its dev ReleaseBinding)
./01-traits.sh                                    # HPA / probes / PVC / alert rules
echo "now: REDIS_ADDR overrides for dev (see 06-promote.sh logic), then ./06-promote.sh staging && ./06-promote.sh production"
