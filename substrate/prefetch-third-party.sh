#!/usr/bin/env bash
set -euo pipefail
cd /home/stanislavgrid/software-factory/substrate
prefetch_third() {
 local ref="$1"
 docker pull "$ref" > /dev/null
 docker save "$ref" | docker exec -i substrate-demo-control-plane ctr -n k8s.io images import --digests - > /dev/null
}
export -f prefetch_third
xargs -P 3 -I '{}' bash -c 'prefetch_third "$1"' _ '{}' < logs/third-party-images.txt
