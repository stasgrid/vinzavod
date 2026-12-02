#!/usr/bin/env bash
# Reconcile the existing installation. Routine startup uses systemd.
set -euo pipefail
cd /home/stanislavgrid/software-factory/substrate
source env.sh
systemctl --user start substrate-bootstrap.service substrate-relay@api.service substrate-relay@registry.service substrate-maintenance.timer
cd source
"$SUBSTRATE_HOME/bin/ate-setup" deploy ate-system --rollout-timeout=5m --sandbox-classes=gvisor --credential-provider='{"name":"k8s.io"}' --ingress-allowed-spiffe-ids=spiffe://cluster.local/ns/ate-system/sa/atenet-client --image-repo ghcr.io/agent-substrate/substrate --image-tag v1.0.0
cd "$SUBSTRATE_HOME"
kubectl patch deployment ate-api-server -n ate-system --type merge --patch-file runtime/api-dns-patch.json
kubectl patch daemonset atelet -n ate-system --type merge -p '{"spec":{"template":{"spec":{"hostAliases":[{"ip":"172.19.0.3","hostnames":["kind-registry"]}]}}}}'
kubectl apply -f runtime/workerpool-live.yaml
kubectl rollout status daemonset/atelet -n ate-system --timeout=90s
./validate.py < logs/smoke-payload.json
