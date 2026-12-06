#!/usr/bin/env bash
set -euo pipefail
cd /home/stanislavgrid/software-factory/substrate
# These are only the containers created for this deployment.
docker start substrate-demo-control-plane kind-registry > /dev/null
if (( $(cat /proc/sys/fs/inotify/max_user_instances) < 1024 )); then
  docker run --rm --privileged --name substrate-inotify-tuning busybox sysctl -w fs.inotify.max_user_instances=1024
fi
docker exec substrate-demo-control-plane ip link set eth0 mtu 1250
network_id=$(docker network inspect kind --format '{{.Id}}')
bridge_name="br-${network_id:0:12}"
network_cidr=$(docker network inspect kind --format '{{range .IPAM.Config}}{{if .Gateway}}{{.Subnet}}{{println}}{{end}}{{end}}' | head -1)
network_gateway=$(docker network inspect kind --format '{{range .IPAM.Config}}{{if .Gateway}}{{.Gateway}}{{println}}{{end}}{{end}}' | head -1)
docker run --rm --privileged --network host --entrypoint nft kindest/node:v1.37.0 -j list table inet mullvad > logs/maintenance-nft.json
python3 - "$bridge_name" "$network_cidr" "$network_gateway" <<'PY' > logs/maintenance-rules.nft
import json,sys
bridge,cidr,gateway=sys.argv[1:]
existing={item.get('rule',{}).get('comment') for item in json.load(open('logs/maintenance-nft.json'))['nftables']}
rules={
 'substrate-demo-internal':f'insert rule inet mullvad forward iifname "{bridge}" oifname "{bridge}" ip saddr {cidr} ip daddr {cidr} accept',
 'substrate-demo-dns-udp':f'insert rule inet mullvad input iifname "{bridge}" ip saddr {cidr} ip daddr {gateway} udp dport 53 accept',
 'substrate-demo-dns-tcp':f'insert rule inet mullvad input iifname "{bridge}" ip saddr {cidr} ip daddr {gateway} tcp dport 53 accept',
}
for name,rule in rules.items():
 if name not in existing: print(f'{rule} comment "{name}"')
PY
if test -s logs/maintenance-rules.nft; then
  docker run --rm --privileged --network host -i --entrypoint nft kindest/node:v1.37.0 -f - < logs/maintenance-rules.nft
fi

# A previous forced node-agent rollout can leave a stale Unix listener path.
# Restart only its container when the shared support socket is missing.
if ! docker exec substrate-demo-control-plane test -S /var/lib/ate/worker-support.sock; then
  agent_container=$(docker exec substrate-demo-control-plane crictl ps --name '^atelet$' -q | head -1)
  if test -n "$agent_container"; then
    echo 'Recovering missing atelet worker-support socket'
    docker exec substrate-demo-control-plane crictl stop --timeout 0 "$agent_container"
  fi
fi
