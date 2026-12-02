# AI/ML Platform Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Deliver the approved working local AI/ML and developer platform in OpenChoreo.
**Architecture:** FastAPI/static workbench and training CLI use local Ollama, persistent pgvector and authenticated MLflow. Native Projects/Components/Resources/Workflows make the applications operable through OpenChoreo.
**Tech Stack:** Python/FastAPI, PostgreSQL16/pgvector, Ollama CPU, MLflow/scikit-learn, HTML/CSS/JavaScript, Kubernetes/Helm/OpenChoreo1.3.3.
**Spec:** docs/superpowers/specs/2026-11-15-ai-ml-platform.md

## Global Constraints

- Preserve existing projects and local gateway bindings; no paid APIs or host Docker socket.
- Never commit secrets or expose them through UI, logs, URLs or Workflow parameters.
- True pgvector retrieval, real local generation, real MLflow metrics/artifacts/model versions; no invented healthy states.
- Persist user documents/models/experiments; CPU baseline, no GPU availability claim.
- Use the exact HTTP interface and settings contract in the spec. Test at those public HTTP/CLI seams.

### Task 1: Authenticated application and ML/RAG interfaces

**Files:** Create services/workbench/workbench/{app,settings,store,rag,ml,train}.py, services/workbench/requirements.txt, services/workbench/Dockerfile, services/workbench/tests/.
**Interfaces:** Consumes spec settings and HTTP contract; produces app callable workbench.app:app, public endpoints, python -m workbench.train CLI, Docker image listening8080. Static/UI and guide content directories are provided by Task2; serve /static paths relative to BASE_PATH, preserve root deployment support. Include packaged docs/templates via configurable paths when present.

- [x] Write one failing HTTP authentication test; run it, then implement only enough session/bearer authentication to pass.
- [x] Add upload/list/retrieve tests one slice at a time, using disposable PostgreSQL and a deterministic HTTP embedding boundary; implement DB initialization, atomic document/index persistence and vector retrieval. Reject empty/invalid/oversize content and dimensions.
- [x] Add chat unavailable/empty/success tests through HTTP, implement bounded Ollama calls and source-aware responses; the answer must come from Ollama.
- [x] Add real sklearn/MLflow-boundary CLI and HTTP job/prediction tests; implement deterministic train/test split, registration, safe artifact loading from the configured registry and serial training jobs. Persist job status and sanitize errors.
- [x] Run focused tests during cycles, full application suite once at completion; build source package/container; commit only Task1 paths and write task report with red/green evidence and API examples.

### Task 2: Workbench UI, guides and developer starters

**Files:** Create services/workbench/static/{index.html,app.js,style.css}, content/guides/*.md, content/templates/{fastapi,web,worker}/, services/workbench/tests/test_static.py.
**Interfaces:** Consumes Task1 HTTP contract; produces Russian-language responsive workbench, real dynamic API views and authored guide/template data. BASE_PATH must support /workbench-http gateway prefix. UI fetch credentials same-origin, session token only in the login field until exchange, never persistent browser storage. Changes to backend require messaging the owner; do not edit Task1 files.

- [x] Verify static routes contract and navigation at root and prefixed deployment before implementation; test missing assets/unsafe markup at public surface when meaningful.
- [x] Build sidebar navigation for Overview, AI Lab(document upload/search/chat), ML Lab(experiments,train,predict/models), Developer Hub(templates/guides/API), operations links. Use actual response data, explanatory empty/error/loading states, accessible forms and escaped document/model text.
- [x] Populate guides for onboarding, RAG, model lifecycle, development, promotion/rollback, security, restart/capacity and API. Create usable starter source with health checks, bounded requests, no credentials, Dockerfiles and local commands.
- [x] Verify JS syntax, assets/links and real HTTP integration; commit only Task2 paths and report evidence.

### Task 3: Native platform infrastructure and deployment

**Files:** Create deploy/{render,apply,smoke}.py, deploy/metrics-override.yaml, deploy/config.example.json, docs/OPERATIONS.md, tests/test_deployment.py.
**Interfaces:** Consumes built Task1 image+Task2 assets and existing k3d-openchoreo context; produces Projects ai-lab/ml-lab/developer-hub, safe resource types, workload/components, per-environment release bindings and native train/evaluate workflows. Generated secret manifests live outside git.

- [x] Reproduce existing operator failure through pod events/status; persist a modest resource/startup-probe Helm override; roll out and observe readiness/restart stability.
- [x] Test rendered manifests for unsafe exposures, default passwords, missing PVC retention and wrong owners; implement native project/resource/component generation, secret refs, policies and limits. Keep shared infrastructure bounded, MLflow and app use separate DBs/users, do not use demo/demo CRT.
- [x] Resolve image versions/digests, build/import or push local image, initialize retained DB/model/artifact storage and generated credentials via existing OpenBao/ESO. Download allowlisted models into persistent Ollama volume, local-only mode.
- [x] Deploy runtime and catalog entries in dependency order; verify native bindings Ready. Add train/evaluate WorkflowRun and starter/scheduled task Components. Verify API operation, native workflows, dev→staging promotion and rollback.
- [x] Run end-to-end smoke against real dependencies and regression checks for existing services/login; save non-secret evidence. Commit deploy source, overrides and operations docs.

### Task 4: Review, recovery checks and delivery

**Files:** Update docs/OPERATIONS.md and docs/VERIFICATION.md; source fixes only where reviews identify issues.
**Interfaces:** Consumes complete branch and approved spec; produces independent Standards and Spec reviews, verified deployment and desktop entry/guide.

- [x] Review Task1 and Task2 against their brief/spec/quality; address important findings and rerun covering tests.
- [x] Perform AI Hero two-axis branch review against initial spec commit; fix significant defects with scoped re-review.
- [x] Restart app/DB/model processes without deleting volumes; prove documents, vectors, model cache, experiments and artifacts survive. Check failed-auth and local bindings.
- [x] Verify all controllers/PVCs/Helm releases healthy, actual local URLs and examples, source git status, resource headroom and compiled docs. Copy entry-point + guide to desktop with private credentials kept0600.
