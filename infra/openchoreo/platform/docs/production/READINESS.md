# Unified entry and production readiness — initial audit

Audited 2026-11-15, before implementation. Existing baseline: d20b252. This document records observed state and the proposed migration; it does not certify production readiness.

## Verified state

- One k3d Kubernetes control-plane node, no external IP; application and controller pods Ready. One historical failed acceptance WorkflowRun remains from intentional maintenance; successful retry and current training runs are retained.
- OpenChoreo1.3.3, ThunderID1.0.1, MLflow3.18; Forge is a separate FastAPI application managed by OpenChoreo.
- Public browser origins currently use HTTP over loopback/Docker-private gateways. Existing host applications and current gateway bindings are preserved.
- Forge browser authentication uses a shared access token exchanged for its own signed cookie; MLflow uses separate Basic credentials; OpenChoreo uses ThunderID OAuth/OIDC.
- Read-only OIDC discovery confirms authorization-code, PKCE S256 and RP-initiated logout endpoint.
- Authenticated read-only flow audit at2026-11-15T20:37:24.502793+00:00 confirms Backstage uses Default Authentication Flow01900000-0000-7000-8000-000000000061. It has credentials/authz/assertion nodes, but no SSO session nodes. A separate existing Console flow068 has SSOCheckExecutor and SessionExecutor. Both flows report isReadOnly=false.
- Existing data persistence, model training, real RAG, promotion/rollback and local backup restoration are verified in docs/VERIFICATION.md. Latest tested backup contains13documents,34vectors and6registered model versions. The demonstrated backup is on this same machine.
- Host has OpenSSL and user NSS certutil; passwordless sudo is unavailable. Installing a system-wide CA cannot be assumed. Public-domain trusted TLS requires domain/DNS control; private TLS needs explicit client trust distribution.

## Recommended identity and entry design

Use one branded HTTPS entry portal, the existing identity provider, and native OIDC sessions. Keep the OpenChoreo control UI and MLflow on controlled application subdomains behind the same edge initially; they remain reachable from the portal with the same identity. A one-login user journey must be demonstrated in a browser, including logout, and cannot be inferred from links or a common user database.

1. Create a mutable shared SSO-enabled copy of the current default flow, inserting session reuse while preserving AuthorizationExecutor and AuthAssertExecutor downstream. Keep original client associations for rollback; test a new canary/Forge client first.
2. Give Forge a dedicated OIDC confidential client, authorization-code+PKCE, strict state/nonce/issuer/audience/signature checks and server-side revocable sessions. Replace human shared-token login with ordinary account sign-in. Give automation separate restricted credentials; preserve existing native training identity.
3. Map explicit IdP groups to platform roles, deny unknown identities, and distinguish human accounts from automation. Forge remains a shared team corpus unless tenant isolation is explicitly requested.
4. Integrate MLflow through its supported authorization function and short-lived authenticated identity assertions, without distributing admin credentials or trusting caller-supplied identity headers. Keep authenticated internal training paths and native model permissions.
5. Add a restricted HTTPS edge, exact redirect/origin/host allowlists, secure cookies and proxy trust configuration. Remove browser reliance on token/password files. Preserve internal service names, current data and a tested rollback path.

A literal single hostname with /forge,/console,/mlflow is an alternative, but requires additional upstream base-path/asset/API/artifact validation. Rebuilding OpenChoreo's Backstage into one custom UI would add ongoing upstream maintenance. The initial recommendation minimizes those compatibility changes while giving one entry and one login.

## Production acceptance beyond SSO

- Deployment target and exposure: internal workstation/VPN, public single host, or separate production infrastructure; canonical DNS and certificate authority follow this choice.
- Availability: a single workstation and local-path volumes cannot survive host/disk loss. HA requires independent nodes/failure domains and suitable database/storage/identity topology, not extra replicas on this host.
- Recovery: select and prove a protected off-machine backup destination, retention, encryption/key recovery and restore procedure. Define acceptable data loss and recovery time. Local restored snapshots remain useful evidence but do not protect against disk loss.
- Operations: repeatable declarative deployment, version/digest control, restricted service identities, request/resource limits, health/metrics, actionable alert delivery and safe update/rollback.
- Verification: real OIDC browser login across portal/control/MLflow, non-admin denial, spoofed headers/replayed callback rejection, logout/session expiration, real RAG/train/predict regression, workload restarts and recovery to a separate database/storage target.

The deployment contour and off-machine recovery target require user-specific infrastructure details. Existing authorization to unify sign-in is recorded in chat; public exposure, purchases or arbitrary external destinations are not inferred.

## Evidence and primary sources

- docs/research/2026-11-15-unified-auth-production.md — AI Hero background research with exact installed-version source references and live-audit provenance.
- services/workbench/workbench/auth.py and settings.py — current browser/CLI authentication.
- deploy/backup.py and docs/VERIFICATION.md — current retained data and tested local restoration.
- https://openchoreo.dev/docs/platform-engineer-guide/deployment-topology/ — TLS and deployment topology.
- https://openchoreo.dev/docs/getting-started/try-it-out/on-your-environment/ — environment setup, production TLS/OpenBao distinctions.
