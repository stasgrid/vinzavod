#!/usr/bin/env bash
set -euo pipefail
case "${1:-}" in
  api)
    relay_ip=$(docker inspect -f '{{(index .NetworkSettings.Networks "kind").IPAddress}}' substrate-demo-control-plane)
    relay_listen=16443
    relay_destination=6443
    ;;
  registry)
    relay_ip=$(docker inspect -f '{{(index .NetworkSettings.Networks "bridge").IPAddress}}' kind-registry)
    relay_listen=15002
    relay_destination=5000
    ;;
  *) echo 'Expected api or registry' >&2; exit 2 ;;
esac
test -n "$relay_ip"
exec /usr/bin/mullvad-exclude /usr/bin/socat "TCP4-LISTEN:$relay_listen,bind=127.0.0.1,reuseaddr,fork" "TCP4:$relay_ip:$relay_destination"
