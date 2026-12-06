#!/usr/bin/env bash
set -euo pipefail
# Run after stopping the Substrate demo. Removes only its tagged rules.
cd /home/stanislavgrid/software-factory/substrate
docker run --rm --privileged --network host --entrypoint nft kindest/node:v1.37.0 -j -a list table inet mullvad > logs/rollback-rules.json
python3 - <<'PY' > logs/rollback-rules.nft
import json
for item in json.load(open('logs/rollback-rules.json'))['nftables']:
    rule=item.get('rule',{})
    if rule.get('comment','').startswith('substrate-demo-'):
        print(f"delete rule inet mullvad {rule['chain']} handle {rule['handle']}")
PY
docker run --rm --privileged --network host -i --entrypoint nft kindest/node:v1.37.0 -f - < logs/rollback-rules.nft
docker run --rm --privileged busybox sysctl -w fs.inotify.max_user_instances=128
