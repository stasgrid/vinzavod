#!/usr/bin/env bash
# Installs Kata Containers 4.3.1 (static release) into /opt/kata for the local
# sandbox backend. Docker is not reconfigured and not restarted (that would
# restart the k3d cluster); containers opt in with
#   docker run --runtime io.containerd.kata.v2 ...
#
# Usage: sudo bash ops/install-kata.sh ~/Downloads/kata-4.3.1/kata-static-4.3.1-amd64.tar.zst
# Undo:  sudo rm -rf /opt/kata /usr/local/bin/containerd-shim-kata-v2
set -euo pipefail

TARBALL=${1:?path to kata-static-4.3.1-amd64.tar.zst}
EXPECTED=1463a2b86845f4d3d8e87f2f764ec59856fc0fee3520967a79ade32762be2e97 # GitHub release asset digest

[ "$(id -u)" -eq 0 ] || { echo "run with sudo" >&2; exit 1; }
[ -e /opt/kata ] && { echo "/opt/kata already exists; remove it first" >&2; exit 1; }
[ -c /dev/kvm ] || { echo "/dev/kvm is missing" >&2; exit 1; }

echo "$EXPECTED  $TARBALL" | sha256sum -c -
zstd -dc "$TARBALL" | tar -C / -x ./opt/kata
ln -s /opt/kata/runtime-rs/bin/containerd-shim-kata-v2 /usr/local/bin/containerd-shim-kata-v2
restorecon -R /opt/kata /usr/local/bin/containerd-shim-kata-v2 2>/dev/null || true

echo "Installed. Check (as your user):"
echo "  docker run --rm --runtime io.containerd.kata.v2 busybox uname -r"
echo "A kernel version different from '$(uname -r)' means the container ran in a Kata VM."
