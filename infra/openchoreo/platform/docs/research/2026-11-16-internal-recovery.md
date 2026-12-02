# Internal single-machine recovery research

Date: 2026-11-16. Research only: no installation, backup execution, service stop, restore or cluster mutation was performed. No private files, Desktop credentials, Secret payloads or Helm values were read. Recommendations below are proposed operating design, not verified recovery results.

## Recommendation

Use one encrypted **cold recovery set** per scheduled maintenance window, plus the existing logical PostgreSQL/artifact export for portable application recovery. Drain writes and active jobs, cleanly stop stateful application processes, stop the named k3d cluster, copy its control-plane state and persistent storage while stopped, then restart/unseal in a guaranteed recovery path. Encrypt with the official age CLI and publish only after all producer/encryptor/verification steps succeed. The whole-copy approach covers identity and secret storage with substantially fewer independently coordinated backup mechanisms.

This is an internal, single-host recovery profile. It is neither HA nor protection from machine/disk loss until a separate destination **and decryption key custody** are supplied and tested. OpenBao's current filesystem backend remains explicitly discouraged by upstream for production: it is nontransactional, has no system-level file locking and supports only one node. Cold backup does not remove that limitation. Do not combine backup work with an untested storage migration. [OpenBao 2.5 filesystem backend](https://openbao.org/docs/2.5.x/configuration/storage/filesystem/).

## Local evidence and coverage

Read-only metadata inspection found k3d v5.9.0, one node named `k3d-openchoreo-server-0` running K3s `v1.36.1+k3s1`, and OpenBao image `quay.io/openbao/openbao:2.5.1`. The k3d CLI's displayed *default* K3s image is v1.35.5; it is not the version to use for this restore. Docker mounts `/var/lib/rancher/k3s` from an anonymous Docker volume. All 14 observed PVs have local paths beneath `/var/lib/rancher/k3s/storage`, and node affinity to that same node. Sources: live `kubectl get nodes,pv,pvc`, selected Pod volume/mount metadata and restricted Docker mount/image inspection on this date.

| Recovery component | Observed persistent location / required capture |
| --- | --- |
| PostgreSQL: workbench, MLflow, MLflow auth | `data-r-vector-database-development-19ba2c59-0` PVC; copy entire PGDATA with its WAL and any discovered tablespaces |
| MLflow artifacts | `mlflow-artifacts` PVC; preserve paths and numeric ownership |
| Thunder identity SQLite | `thunder-database-pvc`, mounted at `/opt/thunderid/database`; capture complete directory and sidecars |
| Thunder signing/encryption and certificates | `thunder-secrets-pvc` and `thunder-certs-pvc`, mounted at `/opt/thunderid/config/secrets` and `/opt/thunderid/config/certs` |
| Backstage SQLite | `backstage-db` PVC, mounted at `/app/.config/backstage`; capture whole directory |
| OpenBao | `data-openbao-0` at `/openbao/data`, `audit-openbao-0` at `/openbao/audit`; capture full persistent directories, original seal material and config |
| Registry, models, observability | Remaining registry, Ollama, OpenSearch, Prometheus, Alertmanager and observer-alerts PVC directories also fall beneath storage |
| Kubernetes identity/configuration | Full `/var/lib/rancher/k3s/server`, including datastore, token, certificates and credentials |
| Host recovery inputs | Explicit private config allowlist, deployment/bootstrap source, generated runtime, pinned image/build manifests, exact k3d network/port config and TLS edge configuration; exclude backup outputs and encryption identities |

The existing `deploy/backup.py` dumps three databases, role definitions and MLflow artifacts sequentially. It does not itself exclude writers, encrypt, back up Kubernetes/Thunder/Backstage/OpenBao or schedule retention. Its restored application evidence must not be described as a full identity/cluster recovery test. Local source: [`deploy/backup.py`](../../deploy/backup.py), [`docs/OPERATIONS.md`](../OPERATIONS.md), [approved internal profile](../superpowers/specs/2026-11-16-internal-production.md).

## Consistency contract and exact boundaries

For SQLite-backed K3s, upstream specifies `/var/lib/rancher/k3s/server/db/` plus `/var/lib/rancher/k3s/server/token`. Restore both together. The server token encrypts bootstrap data; a different token makes the restored datastore unusable. Copying all of `server` also captures its private certificate/credential state. Verify actual datastore type before implementing: a single server and upstream config suggest SQLite, but metadata alone does not prove it. If embedded etcd or an external datastore is detected, use its documented snapshot/restore procedure instead; do not label a raw directory copy as an etcd snapshot. [K3s backup/restore](https://docs.k3s.io/datastore/backup-restore), [K3s server token](https://docs.k3s.io/cli/token).

For PostgreSQL file copies, the server must be shut down, and the complete database cluster and relevant WAL/tablespaces must be present. Stopping incoming connections alone is insufficient. This rules out live PGDATA tar/cp. A stopped-node cold copy after verified process shutdown is suitable; forced-stop results should remain explicitly crash-consistent until a cloned database successfully replays and validates. [PostgreSQL 16 filesystem backup](https://www.postgresql.org/docs/16/backup-file.html).

Keep SQLite databases with their `-wal` files if present; WAL can contain committed transactions missing from the main file. Preserve all sidecars during cold copy; never remove live sidecars to make a backup look tidy. Online SQLite copies should instead use the backup API or `VACUUM INTO`. [SQLite WAL persistence](https://sqlite.org/wal.html), [SQLite backup API](https://www.sqlite.org/backup.html).

`k3d cluster stop openchoreo` stops the existing cluster's nodes; it is not an application transaction barrier. Version-matched source calls Docker `ContainerStop` with default stop options. Docker sends the configured stop signal, then can force-kill after the grace period (10 seconds on Linux absent an override). Therefore explicitly drain jobs and cleanly stop PostgreSQL, Thunder, Backstage and OpenBao first, recording desired controller state for restart. Stop controllers in a way that prevents immediate recreation; do not assume that killing one Pod keeps it stopped. If graceful stop cannot be established within the budget, abort and restore service rather than advertise a coherent recovery set. [k3d stop command](https://k3d.io/stable/usage/commands/k3d_cluster_stop/), [k3d v5.9.0 StopNode](https://github.com/k3d-io/k3d/blob/v5.9.0/pkg/runtimes/docker/node.go), [Docker stop semantics](https://docs.docker.com/reference/cli/docker/container/stop/).

Do not use `docker pause` as the proof of consistency for nested Kubernetes workloads. This recommendation does not rely on any assumption about recursively freezing their cgroups. Require stopped writers and stopped node state, with no other writer mounting the volume.

## Copy and restart mechanics

Docker documents `docker cp` for running **or stopped** containers and tar streaming when destination is `-`. Preserve numeric ownership in the backup and on restore: normal extraction to the host changes ownership, while `-a` requests source ownership. A stream or archive metadata avoids an intermediate tree owned entirely by the operator. `docker export` explicitly excludes volume contents and is unsuitable here. Docker-managed mounts are distinct from arbitrary in-container mounts; the Docker implementation sets up configured volume mounts for the archive filesystem view. Validate this exact stopped-container/volume path with a synthetic scratch volume before relying on it. [Docker cp](https://docs.docker.com/reference/cli/docker/container/cp/), [Docker export](https://docs.docker.com/reference/cli/docker/container/export/), [Docker archive source](https://github.com/moby/moby/blob/master/daemon/archive_unix.go), [Docker filesystem-view source](https://github.com/moby/moby/blob/master/daemon/containerfs_linux.go).

Prefer separate streamed encrypted members (`server.tar.age`, `storage.tar.age`, `host-config.tar.age`) under one recovery-set manifest. This avoids concatenated tar archives, large plaintext staging and a complicated homemade multipart format. Explicitly include full `server` and `storage`; account for registry/model/observability size before setting the maintenance budget. Capture `/etc/rancher/k3s` config and exact container/network/image specification separately where needed to rebuild the node. An alternative is a pinned helper container mounting the stopped node's K3s volume read-only; Docker documents volume backup/restore through helper containers. No Docker socket needs to be mounted into the helper. [Docker volume backup](https://docs.docker.com/engine/storage/volumes/#back-up-restore-or-migrate-data-volumes).

Proposed automation sequence:

1. Acquire a single host lock shared with deploy/restore; check recipient, key exclusion, disk space, pinned tools, backup destination, cluster identity, PV coverage and no concurrent deploy. Install a durable restart obligation before stopping anything.
2. Enable maintenance ingress, prevent new API/native training and document writes, wait boundedly for existing jobs, then stop application/stateful writers gracefully. Include native workflow jobs and external MLflow clients. Save desired replicas/schedules privately. If a job cannot drain, skip/retry rather than cancel it silently.
3. Stop only `openchoreo`. Check every relevant node is stopped and persistent volumes have no remaining writers. Copy/encrypt under `.partial` filenames; monitor deadline and disk use. Never delete the cluster or prune its volumes.
4. Regardless of copy outcome, restart cluster, wait for OpenBao Pod, run the existing authorized `bootstrap-openbao.py --unseal-only`, restore desired controller state and check dependencies/readiness. Avoid reinitialization. The host supervisor should have its own bounded recovery retry so SIGKILL/process failure does not strand the cluster; a Python `finally` alone is insufficient. OpenBao restart reseals a Shamir-sealed instance. [OpenBao seal/unseal](https://openbao.org/docs/2.5.x/concepts/seal/).
5. Validate complete streams, decrypted archive inventory and hashes, then atomically publish the manifest/set. Record backup and service-recovery outcomes independently. Prune only older complete sets after the replacement verifies; retain a failed-run record without treating partial sets as backups. Proposed initial retention: seven daily sets plus four weekly sets, subject to measured capacity.

An initial proposed maximum outage is 15 minutes, but it is a budget to measure, not a promise. Abort copy early enough to leave restart/unseal time. Do not perform encryption, compression or copying in a way that waits indefinitely. If full storage is too large, define and report a smaller protected-PVC allowlist; do not silently omit registry artifacts or other durable state while calling the result a full-cluster backup.

## age installation and streaming

The official latest release checked is **v1.3.2**, published 2026-08-29. Linux amd64 asset: [age-v1.3.2-linux-amd64.tar.gz](https://github.com/FiloSottile/age/releases/download/v1.3.2/age-v1.3.2-linux-amd64.tar.gz). First-party release SHA-256: `cbe24006683f8eb669266162894b9a522a1af52f2665fbc63a4bb032ed26ac10`. Pin this asset and digest; do not silently follow `latest`. The release publishes a matching `.tar.gz.proof`; the project's versioned Sigsum instructions supply trusted public keys, verifier version `v0.13.1` and policy `sigsum-generic-2025-1`. For Linux adapt their asset/proof download platform to `linux/amd64`, verify before extraction/execution, and retain provenance. [Official release](https://github.com/FiloSottile/age/releases/tag/v1.3.2), [versioned Sigsum verification instructions](https://github.com/FiloSottile/age/blob/v1.3.2/SIGSUM.md).

Use public-recipient encryption for unattended backups. Keep the private decryption identity outside every archived directory, with a separately held off-machine recovery copy. A private key stored only on this host cannot recover from host loss; one stored beside accessible ciphertext does not protect against host compromise. Public recipients can be included in public operating config.

Illustrative streaming shapes, **not executed**:

```bash
set -o pipefail
docker cp -a k3d-openchoreo-server-0:/var/lib/rancher/k3s/server - \
  | age -R /path/to/recipients.txt -o /private/backups/SET/server.tar.age.partial
age --decrypt -i /separate/recovery-identity.txt \
  /private/backups/SET/server.tar.age > /private/restore-test/server.tar.partial
```

The CLI accepts stdin/stdout, `-R` recipient files and `-i` identities. Its authenticated format works in chunks; no Python `read_bytes()` of the entire archive or custom crypto is needed. Wait for every pipeline process; a successful age exit alone does not prove `docker cp` succeeded. On decrypt, wait for age to finish authenticating the entire file before treating extracted data as trusted or promoting the temporary output. Never pipe a possibly truncated decrypt directly into a live target. [age v1.3.2 manual](https://github.com/FiloSottile/age/blob/v1.3.2/doc/age.1.ronn).

Put SHA-256 member checksums, mandatory path/size inventory, creation/quiescence times, datastore type, tool/image versions, PV mapping and omissions in an encrypted manifest. A public outer manifest can contain only ciphertext checksums, opaque member names and version. Checksums detect accidental damage; possession of an age public recipient also permits creating ciphertext, so encryption is not proof of backup author identity. If adversarial replacement is in scope, add a separately authenticated manifest/signature.

## Restore validation and recovery choices

Do not overwrite the live K3s volume, private config, PostgreSQL or any existing PVC during a drill. Validate a copy in stages:

1. With synthetic data only, prove stopped-container cp reads Docker volume contents and preserves required path/ownership semantics; exercise producer failure, encryption failure, interruption, deadline and restart cleanup. No production service need stop for this test.
2. Decrypt every complete backup member to a fresh private scratch target and verify ciphertext/plaintext hashes, manifest inventory and archive path safety. On disposable extracted SQLite copies run `PRAGMA integrity_check`; opening for recovery must never touch the original backup or live files. Enumerate restored files without printing credential contents.
3. Start the cold-copied PostgreSQL in an isolated disposable container using the exact PostgreSQL/pgvector image, no host ports, no network access to production and a fresh writable volume. Check recovery/WAL replay and data invariants. Restore the existing logical dumps separately as already documented. Validate MLflow artifact URIs against restored files, then perform a known model prediction using restored artifacts in the test environment.
4. Start OpenBao 2.5.1 with a fresh copy of its data/audit/config on an isolated network, unseal using copied original material, and prove expected nonsecret metadata exists without logging values. Check Thunder database integrity plus certificate/key file presence and permission metadata; a full restored IdP login/JWKS test is stronger than file existence.
5. For a **complete cluster boot proof**, use a disposable VM on this workstation with its own Docker daemon and disconnected/controlled network. Preserve the original node hostname because current local PV node affinity names it. Use exact K3s image and original token/config, restore `server` and `storage` before first useful startup, then boot, unseal and test identity/app/controller/PVC behavior. The VM must not reach live host services, webhook targets, native registries or shared host bind mounts accidentally. A second renamed k3d cluster on the current daemon is not automatically isolated: restored PV affinity and saved external endpoints can still point at production. Do not claim this full restore has passed until actually run.

For an actual incident with intact container/volume topology, a stopped-node restore into **fresh replacement volumes** preserves a rollback copy. Restore complete directories rather than overlaying SQLite databases onto old WAL sidecars. For machine rebuild, recreate exact container/network/ports and node name from the saved specification; host CA trust, edge config, original private credentials and deploy source are separate recovery inputs. Logical application restore remains the more portable route to a newly installed cluster, but recovering the identity, signing keys, policies and secret stores still needs their own verified restore.

## Online alternative and operating objectives

Coordinated online backup is feasible only with more mechanisms: exclude application/native writes; pg_dump each PostgreSQL DB; copy MLflow artifacts; use SQLite backup API for every Thunder/Backstage/K3s DB; snapshot signing material/config consistently; stop OpenBao file writers for its copy; capture Kubernetes bootstrap token and external desired state. SQLite online backup can restart repeatedly under concurrent writes, so impose deadlines. There is no common transaction across these stores. This is more work and does not remove the OpenBao stop requirement; choose it only if measured cold-copy downtime exceeds the permitted window. [SQLite online backup behavior](https://www.sqlite.org/backup.html).

Proposed daily scheduling gives a nominal RPO of 24 hours **after the first verified successful set**; missed/aborted runs increase it. Publish the age of the last verified recovery point and alert locally when stale. Proposed same-host RTO target is 60 minutes for the protected stores, to be measured by a drill; full machine rebuild RTO is unmeasured and can be much longer. Restore tests on the same disk do not establish survival of disk failure. Until the user supplies an independent destination and confirms recovery-key custody, machine-loss RPO/RTO are unprotected/unverified. Do not describe the current app restore test or a newly encrypted archive as satisfying that external dependency.

## Follow-up: reversible OpenBao file → single-node Raft migration

This is a recommended separate hardening step **after** verified encrypted backup and an isolated migration rehearsal. Raft is upstream production-ready and supports transactions; one Raft voter still has zero failure tolerance. Keep OpenBao at exactly 2.5.1 for the migration so storage conversion and version upgrade are not combined. [OpenBao 2.5 Raft backend](https://openbao.org/docs/2.5.x/configuration/storage/raft/).

Official `bao operator migrate` copies storage ciphertext offline. Destination must not be initialized; existing destination keys can be overwritten. Source is preserved apart from a temporary migration lock. Official docs provide a file-to-Raft example, require `cluster_addr`, permit explicit `node_id`, and instruct updating server configuration then starting/unsealing. Raft must use a separate path from any prior Raft HA storage. [OpenBao 2.5 migration procedure](https://openbao.org/docs/2.5.x/commands/operator/migrate/).

Version-matched code confirms migration needs neither running server nor unsealing/API token: it opens backend storage directly and copies values, excluding migration/core locks. Raft destination is bootstrapped with one peer using the configured node ID and `cluster_addr` host. **Interrupted migration can return exit code 0** through the `errAbort` branch. Require the explicit completion result, no timeout/interruption and successful target verification. Use `-log-level=warn` and private logs because INFO prints copied key paths. [OpenBao 2.5.1 migration implementation](https://github.com/openbao/openbao/blob/v2.5.1/command/operator_migrate.go).

Preservation inference from ciphertext-level copying: barrier/root-key data, seal configuration, token store, policies, KV versions, authentication configuration and identities carry over. Original Shamir unseal shares should remain usable; the initial root token should remain valid **if it has not already been revoked/expired**. Migration does not make a revoked token valid or extend TTLs. Do not generate a new init record, initialize, rekey, rotate or change seal type as part of this migration. Prove original unseal and token behavior on the isolated copy before cutover. Distinguish the root encryption key from an API root token and from Auto Unseal recovery keys; existing seal dependencies must remain available. [Seal/key distinctions](https://openbao.org/docs/2.5.x/concepts/seal/).

Proposed dedicated migrator configuration, run against a **writable copy of the stopped source**, with fresh destination PVC:

```hcl
# /source is the copied original storage "file" directory, not a live mount.
storage_source "file" {
  path = "/source"
}
storage_destination "raft" {
  path    = "/destination/raft"
  node_id = "openbao-0"
}
cluster_addr = "https://127.0.0.1:8201"
```

Illustrative invocation: `bao operator migrate -config=/private/migrate.hcl -max-parallel=1 -log-level=warn`. A writable source **copy** is necessary for the migrator's lock and keeps the original PVC untouched. Set destination ownership/mode for the existing OpenBao UID before running. Do not mount the original source into the replacement server.

For this deliberately single-node topology loopback `cluster_addr` is deterministic; migration and resulting server must agree on it and `node_id`. A verified stable Pod DNS hostname can be substituted for later multi-node use, but never use a host address that points at the live server in a canary. Keep the existing API listener, certificate validation, seal, audit and resource/security configuration, changing only storage and required cluster addressing. Replace the original `storage "file"` stanza with `storage "raft" { path = "/openbao/raft/raft"; node_id = "openbao-0" }` when the fresh destination volume is mounted at `/openbao/raft` (render ordinary multiline HCL, not semicolon syntax). Ensure the cluster listener binds port 8201 appropriately. Do not retain separate `ha_storage`; Raft disallows it. Preserve `api_addr` for existing clients. These are a proposed mount layout and config delta, not a dump of existing private settings. [Raft requirements](https://openbao.org/docs/2.5.x/configuration/storage/raft/), [server configuration](https://openbao.org/docs/2.5.x/configuration/).

Suggested rehearsal/cutover gates:

1. Save original controller/config specification privately and record the old PVC. Obtain and fully decrypt/validate a complete encrypted cold recovery set first. No migration based on a live, uncoordinated file copy.
2. Rehearse from the copied file backend into a fresh disposable Raft destination, using 2.5.1 and no production network access. Keep original audit files/config available on a copied writable audit target: audit failures must not be concealed by disabling auditing in the final system.
3. Start only the canary using the migrated destination, identical seal configuration, isolated API port and no host exposure. Without initialization, require status `initialized=true`, then unseal with original material; verify one leader/voter named `openbao-0`, original cluster identity, original administrative authentication and policy/auth/KV metadata. Compare expected secrets **in memory** and output only aggregate match counts, never values or raw init/token records. Use a read-only policy check before any isolated synthetic write/read/delete.
4. Restart the canary and repeat unseal/read checks; write a synthetic key in the isolated canary, restart and prove persistence. Save a Raft snapshot and restore it to a second disposable copy, then verify original seal material and content. Do not call this evidence a live migration.
5. For cutover, acquire deployment/maintenance lock and boundedly stop OpenBao writers/service, preserving old PVC and desired replicas. Make a fresh final cold source copy; any earlier rehearsal copy is stale once production has written again. Repeat migration into another fresh destination with tested config. Never run original and replacement against the same directory or serve both versions concurrently.
6. Patch the replacement mount/storage config while stopped, retain old PVC/config intact, start and unseal through the existing helper, then verify real ESO reconciliation, Store readiness, authentication, application readiness and audit writes. Keep upstream clients unchanged. Record cutover time and whether post-cutover secret/config writes occurred. Take and verify a new encrypted recovery set containing the new PVC and restore instructions.
7. Before accepting client writes, failed verification can roll back by stopping replacement and restoring old mount/config. **After writes resume, old-PVC rollback loses those newer secret/lease/token changes.** Freeze writes and reconcile/re-migrate from authoritative Raft data for a later rollback; never present old-storage switching as lossless after cutover. Interrupted migration destination is not bootable evidence; retain/discard it privately, and retry against a clean destination. Clear a stale source-copy lock with documented `-reset` only after proving no migrator remains active.

Raft enables supported online `bao operator raft snapshot save FILE`, followed by authenticated `snapshot restore FILE`; this complements cold packaging and can reduce future OpenBao-specific downtime. Verify `list-peers` and snapshot restoration on disposable targets. [Raft operator commands](https://openbao.org/docs/2.5.x/commands/operator/raft/). In 2.5.1, `snapshot save -` is **not stdout**: the implementation opens the supplied path literally with mode0600. Use a private bounded staging file, then stream it into age and remove staging after successful verification, or implement a separately reviewed streaming API path. [Snapshot save source](https://github.com/openbao/openbao/blob/v2.5.1/command/operator_raft_snapshot_save.go). Normal snapshot restore checks seal-key consistency; avoid `-force` for this same-seal migration drill because that bypasses the useful check. [Snapshot restore source](https://github.com/openbao/openbao/blob/v2.5.1/command/operator_raft_snapshot_restore.go).

No migration or rehearsal was executed during this research. Both the old backend limitation and any later successful migration status must be reported according to actual evidence, not this recommendation.
