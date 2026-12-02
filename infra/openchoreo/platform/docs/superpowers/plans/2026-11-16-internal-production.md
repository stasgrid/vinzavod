# Internal Production Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Unified internal sign-in and a verified operating profile on the existing machine.
**Architecture:** Forge owns a server-side OIDC session and role seam, shared Thunder browser SSO serves native control UI, and authenticated edge assertions integrate MLflow. An unprivileged HTTPS edge and declarative host/cluster settings preserve existing data and service identities. Automated protected recovery and end-to-end checks complete the operating profile.
**Tech Stack:** Existing FastAPI/PostgreSQL/MLflow3.18/ThunderID1.0.1/OpenChoreo1.3.3, pinned JWT/crypto libraries, HTTPS reverse proxy, systemd user timer.
**Spec:** docs/superpowers/specs/2026-11-16-internal-production.md

## Global Constraints

- Preserve existing cluster/data/host services; no public exposure, remote push, paid API or host Docker socket.
- Secrets/TLS keys/recovery state outside git,0600/0700; never log OAuth codes/tokens/callback query strings or expose admin credentials.
- Production profile is internal single-machine with explicit limits; do not claim HA or verified off-machine backup without actual infrastructure evidence.
- Public HTTP/browser/CLI seams are the test surface; real PostgreSQL/MLflow, signed external OIDC boundary, real deployed end-to-end checks.
- Execute continuously within user authorization; keep one implementation subagent at a time, coordinator owns separate deployment/operations files.

### Task 1: OIDC sessions, permissions and authenticated MLflow bridge

**Files:** Create services/workbench/workbench/{identity,identity_store,mlflow_identity}.py (split further only by real responsibility); modify auth.py/settings.py/app.py/contracts.py, requirements.txt/Dockerfile, deploy/mlflow_entrypoint.py; create tests/test_identity.py and test_mlflow_identity.py under services/workbench/tests. Do not edit static assets or coordinator deployment files.
**Interfaces:** Consume full identity contract/settings from spec. Produce GET/api/auth/config, /auth/login, /auth/callback, GET/api/session, DELETE/api/session, GET/internal/auth/mlflow with exact response/header contract. Existing public API signatures remain; auth dependency returns a principal and enforces roles. Produce supported MLflow authorization_function and preserve Basic service paths.

- [x] Write one failing public config/session test using TestClient HTTPS base URL and existing disposable PostgreSQL fixture, then implement that slice.
```python
def test_oidc_requires_account_sign_in(oidc_client):
    assert oidc_client.get('/api/auth/config').json()['mode'] == 'oidc'
    assert oidc_client.post('/api/session', json={'token':'legacy'}).status_code in (401,403,410)
```
- [x] Add signed OIDC HTTP callback slices one at a time: successful cookie login/GETsession, state/browser binding/replay, bad signature/issuer/audience/nonce/expired token, unknown group denial, safe return target, provider outage. Each new behavior gets red before green. Use an external HTTP server with signed test JWT/JWKS and no provider logging.
- [x] Add role/CSRF/persistent-session/logout/worker versus operator slices through HTTP, then implement DB-backed transactions/sessions and centralized permission enforcement. Record exact settings/interfaces for coordinator and UI task.
- [x] Add actual MLflow HTTP bridge test: valid admin/editor/viewer assertions, forged/expired header, demotion and existing restricted Basic service behavior; implement supported function and configure entrypoint. No internal collaborator mocks.
```python
assert anonymous.get('/api/2.0/mlflow/experiments/search').status_code == 401
assert viewer.post('/api/2.0/mlflow/experiments/create',json={'name':'forbidden'}).status_code == 403
```
- [x] Run focused tests during slices, full application/deployment suite once, compile/diff checks, named-file local commit and report with red/green commands/output. Coordinator builds/deploys.

### Task 2: Unified portal account UX

**Files:** Modify services/workbench/static/{index.html,app.js,style.css}, services/workbench/tests/test_static.py and relevant content/guides. No backend or deployment edits.
**Interfaces:** Consume Task1 GET/api/auth/config and GET/api/session. In oidc mode show account sign-in using provided login_url, remove shared-token field from the flow, show identity/role and respect permissions. DELETEsession logout_url is a trusted server result used for top-level navigation. Legacy mode remains for backwards compatibility/test fixtures. Consume public platform.json canonical console/mlflow/source links supplied by coordinator.

- [x] Write failing public static/HTTP contract for both auth modes, then implement account sign-in, session restore and logout handling without token storage.
```python
assert client.get('/').status_code == 200
assert client.get('/static/app.js').status_code == 200
```
- [x] Add consistent primary navigation/operations links to native tools, identity/role indicator and meaningful forbidden/session-expired feedback. Hide unavailable write controls for viewer while server remains authority. Preserve real RAG/train/predict/guides/templates.
- [x] Verify syntax and real HTTP/browser journey against controlled backend, responsive desktop/mobile and safe rendering. Update guides to SSO/internal TLS/recovery semantics, named-file commit and report. Actual deployed multi-app browser SSO is coordinator acceptance.

### Task 3: HTTPS edge, shared Thunder flow and reversible deployment

**Files:** Coordinator creates deploy/internal.py, deploy/edge.conf.template, deploy/internal.example.json, tests/test_internal_deployment.py, docs/production/{IDENTITY,OPERATIONS}.md; modifies render.py/apply.py as needed without touching Task1-owned files.
**Interfaces:** Consume Task1 settings and MLflow identity header/function; produce canonical HTTPS URLs, shared flow/client, OpenBao/ESO values, pinned edge/app/native workflow images, explicit trusted identity network paths and rollback state in private directory.

- [x] Capture private rollback state, controller/PVC/image baseline and a verified data backup before mutations. Public inventory excludes secrets.
- [x] Test deployment seam for private bindings, no identity-header bypass, TLS/redirect host allowlists and workflow-image synchronization; implement public renderer/config generation with no embedded credentials.
- [x] Build pinned app/edge images, provision private CA/server cert and user NSS trust, private edge auth/bridge/encryption keys. Start restricted TLS edge and verify certificate without disabling verification.
- [x] Create new shared flow preserving authz/assertion, register Forge canary client and exact callbacks/logout, provision group claims; verify first/second browser login then migrate Backstage client. Preserve original flow/client bindings in rollback file.
- [x] Update Thunder HTTPS issuer and browser URLs, compatible internal token/JWKS URLs, native auth consumers/origins, Forge/MLflow/worker secrets and public portal links. Roll out dependency order; actual probes establish latest ready image, not stale controller status.
- [x] Verify forged headers/unauthenticated requests denied, viewer cannot upload/train/admin, one real password entry covers Forge/control/MLflow. Verify logout and explicit limitations. Commit public deployment/runbook sources only.

### Task 4: Backup, operating hardening and delivery verification

**Storage subtask:** Add deploy/bao_storage.py and deploy/unseal.py with tests/test_bao_storage.py. Version-matched research found the installed OpenBao file backend is not upstream production-recommended. Prepare a reversible file→single-node Raft migration using stopped source copies and a fresh retained destination, never touching the original PVC until verified. Exact requirements live in the dedicated storage brief; coordinator performs real cutover only after encrypted cold backup, isolated rehearsal and review. Preserve original Shamir shares/token/seal; no re-init/rekey/version change. Fix unseal-only behavior to fail closed on uninitialized storage. No HA claim for one voter.


**Files:** Coordinator modifies deploy/backup.py or adds deploy/recovery.py, deploy/healthcheck.py, ops/*.service/*.timer, tests/test_recovery.py, docs/production/{OPERATIONS,VERIFICATION}.md; source fixes only for verified failures.
**Interfaces:** Consume stable deployment/runtime identity settings; produce repeatable private encrypted backups, manifest/integrity, retention, scheduler, safe quiescence checks, restore verification, local alerts/status and optional configured off-machine transport.

- [x] Test backup/restore CLI against disposable PostgreSQL and real archive/crypto, including failure cleanup, unreadable/missing key and no plaintext leakage. Implement bounded maintenance/active-job guard and no overlapping backup execution; never silently take an inconsistent snapshot.
- [x] Add user timer and health checks with private logs, accurate exit codes, retention and local visible alerts. Configure supplied external target if available; otherwise emit explicit unverified off-machine status and retain portable encrypted recovery package.
- [x] Apply seccomp/limits/drop capabilities/verified read-only root filesystems and safe writable mounts in small reversible increments; check workloads/controllers/storage after each.
- [x] Run real final RAG/train/predict/native workflow, identity/browser/HTTPS, promotion/rollback and existing login/service regression. Restart relevant processes and prove retained data/sessions; decrypt/restore latest backup into isolated target and verify doc/vector/model counts.
- [x] Run final AI Hero Standards+Spec reviews against e633683; one consolidated fix wave and scoped re-review; verify final live state and clean source, update Desktop entry and credential instructions. Record unresolved external infrastructure requirements honestly rather than marking them passed.

Completion evidence: docs/production/VERIFICATION.md and REVIEW.md; all local tasks completed2026-11-16. External/off-machine destination was not supplied; status remains explicitly unconfigured/unverified per approved single-machine scope. No claim of HA or full-machine DR. Unused internal.example.json omitted by recorded ruling; operator values are generated privately and documented.
