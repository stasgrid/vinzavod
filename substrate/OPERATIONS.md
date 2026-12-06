# Start and operations

The real Substrate runtime runs in its own Docker/kind cluster. OpenHands
creates source on the host; generated applications execute in gVisor actors.
OpenHands itself is not inside an actor.

## Start

Services are enabled and user `Linger=yes` is verified. No terminal or active
login is required. Both dedicated Docker containers use `unless-stopped`.
For manual recovery:

```bash
systemctl --user restart substrate-bootstrap.service
systemctl --user restart substrate-relay@api.service substrate-relay@registry.service
systemctl --user start substrate-maintenance.timer
```

Docker and Mullvad must be available. Bootstrap retries early startup failures.
Maintenance checks the demo's own bridge/DNS rules and node MTU every minute,
including after VPN reconnects, and restores inotify to at least 1024 if needed.
It also restarts the node-agent container if its worker-support socket is missing.
It does not recreate the cluster or touch OpenChoreo or the model bridge.

## Adapter and smoke check

Jason configures this environment variable in the factory process:

```bash
export FACTORY_SANDBOX_COMMAND='["/usr/bin/python3","/home/stanislavgrid/software-factory/substrate/validate.py"]'
```

To check the runtime:

```bash
systemctl --user is-active substrate-bootstrap.service substrate-relay@api.service substrate-relay@registry.service substrate-maintenance.timer
source /home/stanislavgrid/software-factory/substrate/env.sh
kubectl get pods -n ate-system
kubectl get pods -n factory
/home/stanislavgrid/software-factory/substrate/validate.py < /home/stanislavgrid/software-factory/substrate/logs/smoke-payload.json
```

The last command must exit zero with `ok:true`, `health_status:200`,
`runtime:"agent-substrate-gvisor"` and an actual actor ID. It creates and deletes
a fresh actor. status.json records the last verified state; it is not a
continuous health probe. INTEGRATION.md describes the file protocol.

## Logs and endpoints

```bash
journalctl --user -u substrate-bootstrap -u substrate-relay@api -u substrate-relay@registry -u substrate-maintenance --since today
systemctl --user list-timers substrate-maintenance.timer
source /home/stanislavgrid/software-factory/substrate/env.sh
kubectl logs -n factory deployment/file-check-live --tail=30
kubectl logs -n ate-system daemonset/atelet -c atelet --tail=30
```

Management API relay: 127.0.0.1:16443. Registry relay: 127.0.0.1:15002.
validate.py creates its actor proxy automatically; no persistent application
proxy is required. Relays discover Docker IPs at service start. The node agent
has registry host alias 172.19.0.3; update it if containers are deleted/recreated
at different addresses. Ordinary restarts retain their addresses.

## Stop and rollback

```bash
systemctl --user stop substrate-maintenance.timer substrate-maintenance.service
systemctl --user stop substrate-relay@api.service substrate-relay@registry.service substrate-bootstrap.service
docker stop substrate-demo-control-plane kind-registry
```

Disable the bootstrap, both relay instances and maintenance timer if they
should stay off after reboot. After stopping, `./rollback-host-tuning.sh`
removes only the three tagged firewall rules and restores the original inotify
limit of 128. Stop maintenance first or it will restore deployment tuning.

Do not run setup.sh for daily startup; it reapplies the control plane. No full
host reboot or logout was performed during verification. Enabled units,
linger, Docker restart policies, service restarts, maintenance, and live actor
execution were verified. No model bridge service was created or changed.

Avoid force-deleting the atelet Pod during normal operations: overlapping old
and new agents can remove the shared Unix socket during old-agent shutdown.
Maintenance detects a missing socket and recovers its container automatically.

## DNS discovery fix

The inherited pod DNS search list included IGD_MGTS. Resolving the fully qualified
OIDC issuer through that list failed after five seconds, delaying key refresh
until the bridge's create timeout. API logs correlated this with both failed
portal tasks; the stale resume-error file was from an earlier socket incident.

The API Deployment now maps kubernetes.default.svc.cluster.local to the existing
Kubernetes Service IP 10.96.0.1 through HostAliases. TLS and JWT validation are
unchanged. runtime/api-dns-patch.json records the patch, and setup.sh reapplies
it after any control-plane reinstall. Normal service or host restarts preserve
it. If the Kubernetes service CIDR changes, update this mapping.

logs/dns-before-resolver.txt, dns-before-direct.txt and dns-after.txt reproduce
and verify the fix. logs/stress-validation.json records five fresh probe actors;
logs/real-app-stress.json records five additional fresh actors using the real
OpenHands app from task c2714a6606d3 through agent_runtime.sandbox. All ten passed.
See ERROR_PROTOCOL.md for runtime versus application failure classification.
