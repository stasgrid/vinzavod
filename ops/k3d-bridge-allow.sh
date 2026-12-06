#!/usr/bin/env bash
# Lets the k3d containers on the openchoreo-private Docker network talk to each
# other while Mullvad VPN blocks local networks. Without it the k3d load
# balancer cannot reach the node (kubectl from the host fails).
#
# Scope: only packets from 172.29.0.0/24 to 172.29.0.0/24 (container to
# container on one host bridge). Mullvad settings are not changed; the rule
# lives in its own nft table, survives VPN reconnects and never routes traffic
# outside the tunnel. It marks the packets with Mullvad's exclusion marks
# because an accept in our table cannot override a drop in Mullvad's table.
#
# Usage (as root):
#   sudo bash ops/k3d-bridge-allow.sh apply     # add the rule now
#   sudo bash ops/k3d-bridge-allow.sh boot      # also re-apply after every boot
#   sudo bash ops/k3d-bridge-allow.sh remove    # undo both
#   sudo bash ops/k3d-bridge-allow.sh status
set -euo pipefail

TABLE=k3d-bridge
SUBNET=172.29.0.0/24
CT_MARK=0x00000f41   # Mullvad split-tunnel conntrack mark
META_MARK=0x6d6f6c65 # Mullvad split-tunnel packet mark
UNIT=/etc/systemd/system/k3d-bridge-allow.service
SELF=/usr/local/sbin/k3d-bridge-allow

[ "$(id -u)" -eq 0 ] || { echo "run with sudo" >&2; exit 1; }

apply() {
  if nft list table inet mullvad >/dev/null 2>&1 &&
     ! nft list table inet mullvad | grep -q "ct mark $CT_MARK"; then
    echo "Mullvad's firewall does not accept the exclusion mark; nothing changed." >&2
    exit 1
  fi
  nft -f - <<EOF
table inet $TABLE
delete table inet $TABLE
table inet $TABLE {
  chain forward {
    type filter hook forward priority -10; policy accept;
    ip saddr $SUBNET ip daddr $SUBNET ct mark set $CT_MARK meta mark set $META_MARK
  }
}
EOF
  echo "applied: $SUBNET <-> $SUBNET"
}

case "${1:-}" in
  apply) apply ;;
  boot)
    apply
    install -m 755 "$0" "$SELF"
    cat > "$UNIT" <<EOF
[Unit]
Description=Allow k3d container-to-container traffic under Mullvad
After=network-online.target mullvad-daemon.service docker.service
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=$SELF apply
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload && systemctl enable "$(basename "$UNIT")"
    echo "enabled at boot: $UNIT" ;;
  remove)
    nft delete table inet $TABLE 2>/dev/null || true
    if [ -f "$UNIT" ]; then systemctl disable "$(basename "$UNIT")"; rm -f "$UNIT" "$SELF"; systemctl daemon-reload; fi
    echo "removed" ;;
  status)
    nft list table inet $TABLE 2>/dev/null || echo "table inet $TABLE is absent"
    systemctl is-enabled "$(basename "$UNIT")" 2>/dev/null || true ;;
  *) echo "usage: $0 apply|boot|remove|status" >&2; exit 2 ;;
esac
