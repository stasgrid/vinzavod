#!/bin/sh
# Re-run after k3d/docker restart when Mullvad VPN is on.
# 1) CoreDNS: public TLDs via Mullvad DNS (fallback router) + host.k3d.internal -> node IP 172.29.0.2
# 2) default-route MTU 1200 + TCP MSS clamp for WireGuard (MTU 1250) so TLS from pods/containerd does not stall
# 3) node resolv.conf gets Mullvad DNS and /etc/hosts gets host.k3d.internal so containerd can pull.
set -e
K="docker exec -i k3d-openchoreo-server-0 kubectl"
$K apply -f - < "$(dirname "$0")/00-dns-fix-vpn.yaml"
$K -n kube-system rollout restart deploy coredns
docker exec k3d-openchoreo-server-0 sh -c '
grep -q 100.64.0.63 /etc/resolv.conf || printf "nameserver 100.64.0.63\n" >> /etc/resolv.conf
ip route replace default via 172.29.0.1 dev eth0 mtu 1200
grep -q host.k3d.internal /etc/hosts || echo "172.29.0.2 host.k3d.internal" >> /etc/hosts
for c in FORWARD OUTPUT; do
  iptables -t mangle -C $c -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --set-mss 1160 2>/dev/null || \
  iptables -t mangle -I $c -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --set-mss 1160
done'
# host.k3d.internal:18080 (OAuth token + OpenChoreo API used by the build's generate-workload step)
# -> control-plane gateway pod :8080 (the host-published 18080 port is unreachable from the node under VPN)
GW=$($K -n openchoreo-control-plane get pod -l app.kubernetes.io/name=gateway-default -o jsonpath='{.items[0].status.podIP}')
docker exec k3d-openchoreo-server-0 sh -c "
iptables -t nat -C PREROUTING -d 172.29.0.2/32 -p tcp --dport 18080 -j DNAT --to-destination $GW:8080 2>/dev/null || iptables -t nat -I PREROUTING -d 172.29.0.2/32 -p tcp --dport 18080 -j DNAT --to-destination $GW:8080
iptables -t nat -C POSTROUTING -d $GW/32 -p tcp --dport 8080 -j MASQUERADE 2>/dev/null || iptables -t nat -I POSTROUTING -d $GW/32 -p tcp --dport 8080 -j MASQUERADE"
echo "network fix applied" 
