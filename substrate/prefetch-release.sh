#!/usr/bin/env bash
set -euo pipefail
cd /home/stanislavgrid/software-factory/substrate
prefetch() {
  local component="$1"
  local ref="ghcr.io/agent-substrate/substrate/$component:v1.0.0"
  docker pull "$ref" > "logs/prefetch-$component.log" 2>&1
  docker save "$ref" | docker exec -i substrate-demo-control-plane ctr -n k8s.io images import --digests - >> "logs/prefetch-$component.log" 2>&1
}
export -f prefetch
printf '%s\n' podcertcontroller envoy-dataplane ateapi atecontroller atelet atenet ate-idp-server objectstore-plugin kubernetes-secrets ateworker-gvisor | xargs -P 3 -I '{}' bash -c 'prefetch "$1"' _ '{}'
