# Live Substrate integration

Agent Substrate v1.0.0 is deployed in its own kind cluster, substrate-demo,
using official published images and real gVisor sandboxes. The existing
OpenChoreo cluster was not modified.

OpenHands runs on the Fedora host to generate and validate source structure.
Generated app.py executes inside a fresh Substrate gVisor actor. OpenHands
itself does not run inside the actor.

## Factory adapter

Set this in the factory process environment (JSON argv, no shell evaluation):

    FACTORY_SANDBOX_COMMAND=["/usr/bin/python3","/home/stanislavgrid/software-factory/substrate/validate.py"]

For a shell that will launch the factory:

    source /home/stanislavgrid/software-factory/substrate/agent.env

`validate.py` (symlink to bridge.py) accepts one stdin JSON document:

    {"version":1,"files":[{"path":"app.py","content":"..."}],"port":8080,"health_path":"/health","timeout_seconds":20,"image":"python:3.12-alpine"}

It creates an actor from factory/file-check-live, proxies through Substrate's
authenticated router, POSTs the bundle to its /run endpoint, executes app.py,
and confirms HTTP 200 from /health. Dockerfile content is never built or run.
It returns JSON on stdout and deletes the actor. A failure exits nonzero.
Success contains:

    {"ok":true,"health_status":200,"runtime":"agent-substrate-gvisor","actor":"check-...","atespace":"factory","files":[...]}

Only app.py, index.html and Dockerfile are accepted; duplicate names, path
escapes, NUL and payloads over 96000 source bytes are rejected. Actor processes
run as UID/GID 65534 with all capabilities dropped. No host Docker socket is
mounted in agents, workers or app actors. The trusted installation process uses
the Docker CLI on the host.

The bundled image pins python:3.12-alpine by digest. The payload's image field
is informational; it cannot select an arbitrary image. Files returned are the
submitted bundle. This endpoint checks execution, rather than generating code.

## Verified evidence

- logs/bridge-smoke.json: real /health HTTP 200 from an uploaded app.
- logs/bridge-timing.txt: end-to-end bridge completed in 2.95 seconds, exit 0.
- logs/gvisor-proof.jsonl: worker logs show ate.sandbox.class=gvisor, runsc
  RunWorkload, UID/GID 65534, actor start and stop.
- logs/runsc-processes.txt: running gVisor runsc processes captured from node.
- logs/proof-live-actor.json: actual actor lifecycle/worker assignment.
- logs/negative-check.json: deliberately failing app rejected without success JSON.
- agent_runtime.sandbox.validate_in_sandbox was invoked with agent.env and the
  smoke payload, and passed through this exact real Substrate bridge.
- logs/tests-green.log: payload and evidence unit tests.

## Lifecycle/API access

    source /home/stanislavgrid/software-factory/substrate/env.sh
    kubectl get pods -A
    kubectl ate get workers
    kubectl ate get actors -a factory
    kubectl ate create actor example -a factory --template file-check-live
    kubectl ate proxy actor example -a factory 18081:80
    kubectl ate delete actor example -a factory

Substrate exposes gRPC service substrate.ateapi.v1.Control, not a generic
file-upload REST API. The bridge's /run HTTP service is inside the actor and is
reachable only through its authenticated actor proxy. Lifecycle calls use the
cluster's ate-client ServiceAccount identity. No anonymous public API was added.

## Host adjustments and recovery

The original fs.inotify.max_user_instances was 128. It was temporarily raised
to 1024 using a dedicated privileged Docker task, with explicit user approval.
Three tagged, temporary Mullvad nft rules permit internal traffic and DNS on
this demo's own kind bridge only. logs/host-tuning.txt, network-rules.nft and
logs/mullvad-after.txt record the adjustment. rollback-host-tuning.sh removes
only those tagged rules and restores 128; run it after stopping this demo.

The new node's eth0 MTU is 1250 to match the VPN path. IPv6 remains enabled;
Kubernetes needs ::1 internally. The node agent has a host alias for the local
registry because Docker registry names do not reliably resolve through cluster
DNS here. No global VPN switch or OpenChoreo network change was made.

Systemd-managed, task-local excluded socat relays expose the dedicated API at
127.0.0.1:16443 and registry at 127.0.0.1:15002. Enabled user services and
Linger=yes remove the terminal/login dependency. A maintenance timer reconciles
the demo rules after VPN reconnects. See OPERATIONS.md for start, logs and stop.

A clean reinstall or full reboot has not been tested. Live deployment, factory
adapter integration, managed relays, maintenance and actor execution were tested.
The file-check-live template disables golden snapshots for ephemeral validation.
logs/systemd-bridge-smoke.json and systemd-bridge-timing.txt show a managed-relay
execution that completed in 3.38 seconds. Unit definitions are in systemd/ and
installed in ~/.config/systemd/user/. Both Docker containers use unless-stopped.

Final verification after node-agent recovery and another relay restart is in
logs/final-bridge-smoke.json (2.92s), logs/final-adapter-check.log and
logs/final-gvisor-proof.jsonl. The node-agent shared-socket recovery is handled
by maintenance. Earlier failed check artifacts are retained for diagnosis.
