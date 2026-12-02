# Local AI/ML developer platform

Approved by the user in chat: AI Lab, ML Lab and Developer Hub, while preserving existing projects, local access and zero paid API dependencies.

## Outcomes

AI Lab provides an authenticated Russian-language workbench: upload a small text/Markdown/PDF document, persist chunks and actual local embeddings in pgvector, search it, and ask a question with visible source passages. Ollama executes local Qwen3 chat and embedding models; no cloud mode, arbitrary model/URL execution or keyword-search substitution. A tiny CPU model is an explicit baseline, and answer quality is not represented as equivalent to a large model.

ML Lab provides a working MLflow server with authentication, persistent metadata/artifacts, two reproducible scikit-learn training runs on a bundled dataset, metrics and model registration, and prediction through an authenticated API. A native OpenChoreo workflow executes the same training CLI. The workbench can trigger one bounded training task at a time and show real job/run results.

Developer Hub provides native catalog Projects and real running Components for FastAPI inference, web application, background/scheduled evaluation; reusable ComponentTypes/Workflow templates, API reference, working source examples, operational docs and deployment/promotion instructions. Development/staging/production are local environments. Verify promotion and rollback with a lightweight application; do not replicate all heavyweight dependencies into all environments.

## Architecture

Use a new isolated local git repository at ~/openchoreo/platform, branch feat/ai-ml-platform. Existing OpenChoreo definitions and applications are preserved. Author source, deployment renderer, validation and runbooks here. Retain secret material outside git under the existing ~/openchoreo/private directory.

One application image serves FastAPI, authored static HTML/CSS/JS workbench and training/evaluation CLI. Code modules separate HTTP/auth, document retrieval, ML training and DB access. HTTP API is the interface shared by UI and tests. PostgreSQL/pgvector uses persistent storage and separate restricted app and MLflow databases/users. MLflow artifacts persist on a dedicated PVC. Ollama models persist on a PVC. One loaded model and one generation at a time bound CPU RAM usage. Infrastructure must appear as actual OpenChoreo Resources or Components; a list of unrelated Kubernetes pods is insufficient.

Authenticate workbench with a locally generated access token exchanged for an HttpOnly SameSite=Strict session cookie; accept Authorization: Bearer for CLI calls. No token in browser localStorage, URLs, frontend bundles or logs. MLflow uses its own random basic-auth credentials. Gateway exposure remains loopback/Docker-private only. Internal DB and inference have no external endpoints. Add explicit NetworkPolicy, quotas and non-root containers where images support them.

## HTTP interface contract

All /api routes except session creation require session cookie or bearer token. Public /health, /ready and static UI may disclose no secrets. POST /api/session accepts {token}, sets a signed HttpOnly cookie; DELETE /api/session logs out. Protect state-changing cookie requests against cross-origin browser requests. Invalid auth returns 401.

- GET /api/overview: {documents:int,chunks:int,models:[{name:string}],runs:int,services:{database:string,ollama:string,mlflow:string}}.
- GET /api/documents: {documents:[{id:string,title:string,filename:string,chunk_count:int,created_at:string}]}.
- POST /api/documents: multipart file; UTF-8 text/Markdown or extractable PDF, maximum 2 MiB. Returns document record; duplicate content is idempotent. Invalid/empty/oversize content gets an explanatory 4xx. No arbitrary URL fetching.
- DELETE /api/documents/{id}: delete document and vectors, return {deleted:true}; missing ID 404.
- POST /api/search: {question:string,top_k:int=4}; returns {sources:[{document_id,title,excerpt,score}]} from actual vector similarity.
- POST /api/chat: same request; returns {answer:string,sources:[...],model:string,latency_ms:number}. Empty corpus 409, unavailable inference 503; never fabricate a fallback model answer.
- GET /api/experiments: {runs:[{run_id,name,status,metrics:object,params:object,model_version:string|null,created_at:string}]} with real MLflow data.
- POST /api/train: {seed:int=42,n_estimators:int=50}; bounded one-at-a-time job; 202 {job_id,status}; 409 when busy. Background progress is persisted, not a blocking long HTTP request.
- GET /api/jobs/{id}: {job_id,status,run_id:string|null,error:string|null}.
- GET /api/models: {models:[{name,version,run_id,aliases:[]}]} from actual registry.
- POST /api/predict: {features:[number,number,number,number],version:string|null}; returns {prediction:int,label:string,probabilities:[number],model_version:string}. Use a registered platform-trained model; disallow arbitrary pickle/model URL loading.
- GET /api/guide: {pages:[{slug,title,body}]} with authored developer documentation; GET /api/templates returns {templates:[{name,description,files:[{path,content}]}]} for downloadable starter source, never hardcoded secrets.
- GET /metrics: real HTTP latency/request and business counters suitable for Prometheus. Generated /docs and /openapi.json expose actual API contract.

Settings: DATABASE_URL, OLLAMA_URL, CHAT_MODEL=qwen3:0.6b, EMBED_MODEL=qwen3-embedding:0.6b, EMBED_DIM=1024, MLFLOW_TRACKING_URI, MLFLOW_TRACKING_USERNAME, MLFLOW_TRACKING_PASSWORD, PLATFORM_TOKEN, SESSION_SECRET, BASE_PATH (empty or gateway prefix), STATIC_DIR, GUIDE_DIR. No secret defaults outside test configuration.

Training CLI: python -m workbench.train --seed 42 --n-estimators 50. Uses environment MLflow credentials; loads bundled sklearn iris with fixed train/test split, logs held-out accuracy/f1, parameters and model, registers iris-classifier, reports JSON with run_id, model_version and metrics. No user-supplied code. Native WorkflowRun must invoke this CLI and reach MLflow through an explicit authenticated endpoint.

## Acceptance and testing

The approved tests observe HTTP upload/search/chat, experiment/train/predict, and native deployment/workflow endpoints. Fast tests use real DB through a disposable test container where feasible; only Ollama/MLflow network boundaries may use controlled HTTP doubles. Include rejection/size/auth/CSRF/concurrency cases. End-to-end tests must use actual deployed embeddings, generation, MLflow, artifacts and prediction. Persist evidence without credentials.

Repair existing Prometheus Operator reconciliation before declaring monitoring healthy; preserve Helm version and use a persisted override for resources/startup probes. Record image/model digests, bound PVCs, native catalog state, successful training WorkflowRun, promotion/rollback, traffic/logs and measured RAM. Verify existing admin login and existing services still work. Copy a simple entry-point and operating guide to the desktop, without duplicating platform recovery keys.
