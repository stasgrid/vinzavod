# AI/ML developer platform on OpenChoreo 1.3.3

Research date: 2026-11-15. Scope: read-only review of the installed source tree, existing `OPERATIONS.md` / `RESEARCH.md`, pinned upstream v1.3.3 source, and official dependency documentation. This document proposes implementation and verification; it does not claim these applications are deployed. No private credential files were read. User clarification: the platform is for AI/ML applications and developers.

Concrete proposed composition for review: **AI Lab** (local Ollama, vector-backed document chat); **ML Lab** (MLflow, train/evaluate, predict API); **Developer Hub** (FastAPI/web/worker golden paths, builds, development/staging/production, documentation and native monitoring). These can be three catalog Projects while sharing a bounded underlying infrastructure footprint. Sharing must use explicit endpoint dependencies/access rules, not accidental cross-namespace access. Independent project names do not require three copies of every dependency.

Precondition reported by the main agent's separate live inspection: the existing operator has 122 restarts with a 40m CPU / 60Mi memory configuration and a short TLS liveness probe without a startup probe. Diagnose and stabilize the operator before relying on reconciliation/build/promotion tests. This is external runtime evidence supplied by the main agent, not independently measured by this research agent. The main agent also reports AMD Strix Halo hardware plus `/dev/kfd` and a render device; treat GPU as a later verified extension and retain CPU-only baseline scope.

## Recommended coherent platform

Build an **AI Workbench** project with two working paths:

1. **Local RAG**: upload a small Markdown/text document → chunk → locally embed → persist in PostgreSQL/pgvector → ask a question → retrieve matching passages → generate an answer with source citations. Seed it with developer onboarding, deployment, observability, model-serving and recovery documents. Show the retrieved passages separately so retrieval remains inspectable when a tiny CPU model produces weak prose.
2. **Classic ML**: run a small reproducible scikit-learn experiment → log parameters, metrics and model artifact → register a model version in MLflow → evaluate it → promote a tested application release through development/staging/production → invoke a prediction endpoint. Use a bundled or deterministically generated dataset, fixed random seeds, a held-out test set and no external API keys.

These are custom applications hosted on native OpenChoreo primitives. OpenChoreo is the deployment, catalog, workflow, environment and operations layer; it is not itself a vector database, LLM runtime, notebook server or ML experiment tracker. Its source exposes generic service, worker, scheduled-task, resource and workflow extension points. [Service type](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/component-types/service.yaml), [worker type](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/component-types/worker.yaml), [scheduled task type](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/component-types/scheduled-task.yaml), [resource API](https://github.com/openchoreo/openchoreo/blob/v1.3.3/api/v1alpha1/resource_types.go).

Minimum useful long-lived deployment:

| Piece | Role | Suggested representation |
| --- | --- | --- |
| Workbench UI | Documents, chat with citations, experiments, model versions, developer links and runbooks | `deployment/web-application` Component |
| Workbench API | Upload/index/query/predict, health, generated OpenAPI | `deployment/service` Component |
| Ollama | Local chat and embeddings, project-only endpoint | `deployment/service` Component + PVC + probes |
| PostgreSQL + pgvector | Documents, chunks, embeddings, application metadata | Custom safe `ClusterResourceType` + Resource + ResourceReleaseBinding |
| MLflow | Real experiment runs, artifact browsing and model registry | `deployment/service` Component + artifact PVC; metadata in a separate DB/user |
| Train/evaluate | Short-lived deterministic training and quality gate | Custom ClusterWorkflow/WorkflowRun, or in-project worker/job if networking requires it |

Initially avoid a permanent Redis, MinIO, JupyterHub, Kubeflow, distributed training system or extra vector database. PostgreSQL can hold the small demonstration corpus and MLflow can proxy artifacts stored on its PVC. Separate databases and least-privileged users should isolate Workbench data from MLflow metadata even if they share one PostgreSQL instance. MLflow distinguishes a relational metadata backend from artifact storage and supports local filesystem artifacts. [MLflow architecture](https://mlflow.org/docs/latest/self-hosting/architecture/overview), [backend store](https://mlflow.org/docs/latest/self-hosting/architecture/backend-store/), [artifact store](https://www.mlflow.org/docs/latest/self-hosting/architecture/artifact-store/).

MinIO becomes justified when an S3 path is an explicit training/serving requirement, multiple replicas need shared artifacts, or larger datasets must be managed as objects. It is not a prerequisite for a real MLflow demo. A multi-replica service cannot safely share a node-local RWO filesystem by assumption; use one replica for the PVC-backed baseline.

## Local inference and vector storage

Use a small, explicitly selected local model rather than an unbounded default. The official Ollama library currently lists `qwen3:0.6b` at 523 MB (short model digest `7df6b6e09427`) and `qwen3-embedding:0.6b` at 639 MB (`ac6da0dfba84`). Those are download sizes, not runtime RAM or a performance guarantee. Record complete model manifests/digests after pulling. Model naming is a baseline selection, not a claim these are the newest or best models. [Chat model](https://ollama.com/library/qwen3:0.6b), [embedding model](https://ollama.com/library/qwen3-embedding:0.6b).

Ollama supports CPU execution, configurable context, model storage and a local-only mode (`OLLAMA_NO_CLOUD=1`). For this workstation use one loaded model / one concurrent generation, a short context (for example 2048 tokens), bounded output and an explicit model allowlist in the API. Persist Ollama's actual container model directory. Public model pulls require internet once; user documents and prompts can remain local afterward. [Ollama local FAQ](https://docs.ollama.com/faq).

The API should use `POST /api/embed` for both indexing and querying, store embedding model + dimension with each corpus, and reject vectors of the wrong dimension. Use `POST /api/chat` for generation; request non-streaming output initially or correctly parse newline-delimited streaming responses. Suppress thinking where the chosen model supports it and cap generated tokens. Do not substitute keyword matching or a hardcoded answer while calling it vector RAG. [Embedding API](https://docs.ollama.com/api/embed), [chat API](https://docs.ollama.com/api/chat).

For PostgreSQL 16, the pgvector project currently documents a versioned `0.8.7-pg16` image tag. Resolve and record the image digest before deploying; do not silently migrate an existing PostgreSQL major version or volume layout. Initialize `CREATE EXTENSION vector` with an appropriate bootstrap user, then let the application use its own restricted DB user. Exact vector search is sufficient for a tiny corpus; an HNSW index can wait until the dataset warrants it. [pgvector project and documented Docker tags](https://github.com/pgvector/pgvector).

Protect upload size, filename handling and supported MIME types. Start with text/Markdown, explicit limits and UTF-8 errors. Treat uploaded text as data in the RAG prompt; do not give a document the authority to execute tools or change configuration. Avoid arbitrary URL fetching in the first version. These are implementation recommendations, not native OpenChoreo document-processing features.

## Capacity envelope

The parent task states a 30 GiB workstation and a k3d node capped at 16 GiB, with approximately 6 GiB currently consumed. The following are planning budgets, not measurements or Kubernetes guarantees:

| New process | Initial request | Initial limit |
| --- | --- | --- |
| Ollama CPU | 768 MiB–1 GiB, 0.5 CPU | 2.5–3 GiB, 3–4 CPU |
| pgvector PostgreSQL | 192–256 MiB, 0.1 CPU | 512 MiB, 1 CPU |
| FastAPI | 128–192 MiB, 0.1 CPU | 384–512 MiB, 1 CPU |
| Web UI | 32–64 MiB, 0.05 CPU | 128 MiB, 0.5 CPU |
| MLflow single process | 256–384 MiB, 0.1 CPU | 768 MiB–1 GiB, 1 CPU |
| Training (temporary) | 256 MiB, 0.2 CPU | 512–768 MiB, 1 CPU |

Reserve at least 2–3 GiB node headroom for controllers, OpenSearch, filesystem cache, builds and temporary model-load spikes. Run builds and training serially first; verify `docker stats`, actual pod usage and OOM/events while chat, indexing and MLflow are active. Do not infer capacity from requests alone or sum only application limits. The shipped service/worker schemas default CPU and memory requests/limits to small values (100m / 256Mi), so inference overrides are necessary. [Service resource schema](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/component-types/service.yaml).

Keep one Ollama runtime initially. Provide all three environment definitions and a demonstrated promotion path, but avoid three permanently loaded inference replicas. Development can host AI dependencies; staging/production can initially run light API/UI releases with clearly documented dependency strategy. A shared cross-project inference service requires declared connectivity and policy; do not assume namespace DNS creates authorization. If independent environment data/model isolation is promised, provision separate DBs/configuration and measure the additional memory before claiming it.

## Native developer experience to populate

The pinned portal contains catalog integration, scaffolder and TechDocs backend features. Its ComponentType and ProjectType converters generate portal templates from platform definitions. Therefore useful golden paths can be native ComponentTypes/ProjectTypes/Traits rather than a parallel fake catalog:

- **Python inference API**: bounded CPU/memory, `/health` and `/ready`, structured logs, OpenAPI and project-only dependencies.
- **RAG application**: API/UI + declared inference/vector dependencies, corpus/model configuration, document constraints.
- **Model training/evaluation workflow**: image and dataset revision, seed, metrics and registration artifacts; explicit success criteria.
- **Scheduled quality evaluation**: small dataset, bounded runtime and no overlap (`concurrencyPolicy: Forbid`).

The golden-path implementation, scaffolding content and ML business logic must be authored; there is no shipped AI Workbench template in the inspected samples. [Portal backend features](https://github.com/openchoreo/backstage-plugins/blob/v1.3.3/packages/portal-backend/src/features.ts), [ComponentType converter](https://github.com/openchoreo/backstage-plugins/blob/v1.3.3/plugins/catalog-backend-module-openchoreo/src/converters/CtdToTemplateConverter.ts), [ProjectType converter](https://github.com/openchoreo/backstage-plugins/blob/v1.3.3/plugins/catalog-backend-module-openchoreo/src/converters/PtdToTemplateConverter.ts).

OpenChoreo catalog entries should be actual Projects, Components, Resources and dependencies with display names, descriptions and source links. The v1.3.3 UI catalog test explicitly requires Components to reside in the same control-plane namespace as their Project with `spec.owner.projectName`; do not put Components directly in generated project runtime namespaces. Catalog polling defaults to 300 seconds, supplemented by the event forwarder where enabled. Allow refresh time during verification. [Catalog sync test](https://github.com/openchoreo/openchoreo/blob/v1.3.3/test/ui/specs/catalog/catalog-sync.spec.ts), [control-plane values](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/helm/openchoreo-control-plane/values.yaml).

The default deployment pipeline already defines development → staging → production. A ProjectReleaseBinding owns each project/environment runtime namespace; create and wait for it before provisioning project resources. `autoDeploy` does not mean automatically promoting every release to every environment. Use native deployment/release APIs and record the exact image/model versions promoted. MLflow aliases such as `candidate`/`champion` are separate from OpenChoreo environment deployment; promoting an application must deliberately select a model version. [Default pipeline](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/deployment-pipeline.yaml), [Project and bindings](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/project.yaml), [manual deploy/promote example](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/occ-cli/go-greeter-manual-deploy/README.md), [MLflow registry](https://mlflow.org/docs/latest/ml/model-registry/).

Observability: use native component logs/resource state/metrics; add request IDs, request counts, durations, inference duration/tokens and index/training outcome logs to the custom app. Trace propagation and application instrumentation must be implemented; installation of an observability plane alone does not generate semantic RAG spans. Seed healthy traffic and one controlled application error so logs are useful without leaving a broken platform. Link MLflow to real experiments rather than inventing static metric cards. Native capabilities are summarized by the official portal overview, but pinned source and runtime checks decide what is installed. [Portal capabilities](https://openchoreo.dev/explore/backstage-powered-developer-portal/).

## Documentation in the portal

The pinned Backstage app config includes TechDocs with `builder: local`, `generator.runIn: docker`, `publisher.type: local`. This proves configuration exists, not that docs generation works in this Kubernetes deployment: the Backstage pod should not gain a host Docker socket just to build documentation. Prefer prebuilt docs, an explicitly configured external builder, or a small read-only documentation web component for the first complete delivery. Keep the authored source documents in the installation/project repository and verify the actual portal link. [Pinned portal app configuration](https://github.com/openchoreo/backstage-plugins/blob/v1.3.3/app-config.yaml), [TechDocs generation/publishing guidance](https://backstage.io/docs/features/techdocs/how-to-guides/).

Populate: getting started, architecture, create-an-AI-app, upload/index/chat, run/compare/register a model, deploy/promote/rollback, API reference, secret handling, model/corpus provenance, operations/restart, backup/restore, troubleshooting and capacity limits. A developer home/workbench may link into native portal component pages and MLflow; building a separate workbench does not remove the need to populate the real OpenChoreo catalog.

## Jobs, GPU and resource support boundaries

- `deployment/service` supports request-serving HTTP/gRPC/etc. workloads; `deployment/worker` explicitly requires zero endpoints. Ollama therefore belongs to service, not worker.
- `cronjob/scheduled-task` renders a Kubernetes CronJob with scheduling, history, concurrency, backoff and deadline settings. It is suitable for periodic evaluation, not an always-running queue consumer. The shipped scheduled-task allows no traits, and the shipped PVC trait patches Deployments only. Do not attach that PVC trait to a CronJob expecting it to work.
- Generic Workflows/ClusterWorkflows can render arbitrary Argo workflows. Training can use this path, but WorkflowRun pods execute in workflow-plane namespaces. Verify MLflow reachability and explicit networking for those pods; do not blindly reuse project-local service DNS or assume workflow jobs inherit data-plane component dependencies.
- GPU requests are not present in the shipped CPU/memory-only service schema. A custom type/trait can render an extended resource such as `nvidia.com/gpu`, but GPU support also needs compatible hardware/host drivers/container runtime exposure, k3d device plumbing and a Kubernetes device plugin. Do not report GPU availability before a scheduled pod actually uses it. CPU inference is the practical default here.

[Worker validation](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/component-types/worker.yaml), [scheduled-task type](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/component-types/scheduled-task.yaml), [PVC trait](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/component-traits/pvc-trait.yaml), [generic workflow sample](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/workflows/github-stats-report/workflow-github-stats-report.yaml), [workflow namespace implementation](https://github.com/openchoreo/openchoreo/blob/v1.3.3/internal/pipeline/workflow/pipeline.go), [Kubernetes GPU requirements](https://kubernetes.io/docs/tasks/manage-gpus/scheduling-gpus/).

## Identity and API facts

The v1.3.3 OpenAPI has `POST /api/v1/namespaces` and automatically adds `openchoreo.dev/control-plane=true`. `POST /api/v1/namespaces/{namespaceName}/projects` accepts a Kubernetes-style Project body. Scoped roles and bindings are exposed as `/api/v1/namespaces/{namespaceName}/authzroles` and `/authzrolebindings`; cluster roles/bindings have separate `/api/v1/clusterauthzroles` and `/api/v1/clusterauthzrolebindings` endpoints. If using kubectl for namespaces, apply the control-plane label explicitly. [Pinned OpenAPI](https://github.com/openchoreo/openchoreo/blob/v1.3.3/openapi/openchoreo-api.yaml).

There is no Team CRD or teams CRUD path in the inspected OpenChoreo API. An authorization binding matches an identity claim (for example `groups: ml-developers`) and maps roles at namespace/project scope. Users/groups are identity-provider entities; creating a namespace called `ml-team` does not create a real group or user entitlement. Do not fabricate accounts or reset existing identity settings just to make an ownership card look full. [AuthzRole example](https://github.com/openchoreo/openchoreo/blob/v1.3.3/config/samples/v1alpha1_authzrole.yaml), [AuthzRoleBinding example](https://github.com/openchoreo/openchoreo/blob/v1.3.3/config/samples/v1alpha1_authzrolebinding.yaml), [ClusterAuthzRoleBinding example](https://github.com/openchoreo/openchoreo/blob/v1.3.3/config/samples/v1alpha1_clusterauthzrolebinding.yaml).

MLflow and a custom Workbench HTTP endpoint do not automatically inherit portal OAuth merely because they run under OpenChoreo. Keep service exposure within the authorized local profile and configure concrete host/CORS/auth controls appropriate to each app. MLflow 3.5+ documents host validation, CORS and frame protections; allow exact local gateway/service hostnames rather than disabling middleware globally. [MLflow network protection](https://mlflow.org/docs/latest/self-hosting/security/network/).

## Sample review and safe defaults

`url-shortener` is the better generic platform example: four Components plus a PostgreSQL Resource, resource output dependency injection, a persistent DB example and a multi-service trace/alert scenario. `latency-lab` adds auth, cache, artificial latency/failure and an intentionally broken sibling; this is useful for incident exercises but consumes more pods/builds and does not supply ML functionality. For the clarified AI/ML goal, borrow their project/dependency/release patterns and avoid deploying both unrelated demos just to inflate the catalog. [URL shortener](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/from-source/projects/url-shortener/README.md), [Latency lab](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/from-source/projects/latency-lab/README.md).

Critical PostgreSQL CRT findings from pinned source:

1. `02-create-demo-user.sh` unconditionally creates `demo` with SUPERUSER and password `demo`; `adminEnabled: false` only hides Adminer. Remove this script entirely in a distinct safe custom CRT **before first initialization**. Do not overwrite a shared existing CRT without assessing existing consumers.
2. Persistence defaults to false; use PVC storage from initial creation. `volumeClaimTemplates` is immutable, so toggling persistence later is not a safe migration.
3. `persistentVolumeClaimRetentionPolicy.whenDeleted: Delete` and Resource `retainPolicy: Delete` can destroy data on Resource/Project deletion. Explicitly select retention semantics and maintain a tested backup; a PVC alone is not a backup.
4. Init SQL runs only on an empty PGDATA. Future schema updates need a migration path. Reapplying a Resource does not rerun init SQL.
5. Passwords are generated by ESO once (`refreshInterval: "0"`). Deleting credential Secrets while retaining an initialized DB can generate a password that no longer matches its database role. Back up/recover credentials and DB together; never test recovery by deleting Secrets indiscriminately.

[Full PostgreSQL CRT](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/cluster-resource-types/postgres.yaml). These are directly verified source facts, not findings from production testing.

Other sample pitfalls: manifests track the mutable sample-workloads `main` branch; pin a known commit such as the already used `0b8ae2b15ca189507a0c86dff7cbc4f6ec0e16fd` after checking required files. URL-shortener frontend alerting requires a notification channel and correctly ordered ReleaseBinding configuration before the first autoDeploy; the from-image README documents the failure. Do not run sample scripts via `curl | bash`, deliberately starve the database, register fake email/webhook destinations or leave intentional failures active during baseline completion. [Frontend source manifest](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/from-source/projects/url-shortener/components/frontend.yaml), [alert ordering](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/from-image/url-shortener/README.md), [pinned sample source](https://github.com/openchoreo/sample-workloads/tree/0b8ae2b15ca189507a0c86dff7cbc4f6ec0e16fd/project-url-shortener).

## Acceptance evidence to collect

Useful inspection commands for the implementation phase (resource names/namespaces are selected by the approved manifests):

```bash
~/.local/bin/kubectl --context k3d-openchoreo get projects,components,resources -n default
~/.local/bin/kubectl --context k3d-openchoreo get projectreleasebindings,resourcereleasebindings,releasebindings -n default
~/.local/bin/kubectl --context k3d-openchoreo get pods,pvc -A
docker stats --no-stream k3d-openchoreo-server-0
```

Native CLI actions documented upstream, after selecting/logging into the correct namespace and project: `occ component workflow run <name>`, `occ component workflowrun logs <name>`, `occ component deploy <name>`, `occ component deploy <name> --to staging`, `occ component logs <name> --env development`, `occ resource promote <name> --env development`. These are future operational examples; research did not execute mutations. [CLI build/deploy sample](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/occ-cli/go-greeter-manual-deploy/README.md), [resource promotion implementation](https://github.com/openchoreo/openchoreo/blob/v1.3.3/internal/occ/cmd/resource/resource.go).

1. Catalog shows real project, all app Components, resource and meaningful descriptions; links open their actual native pages.
2. All deployed release/resource/project bindings report ready; app and DB probes succeed; no unexpected Pending/CrashLoop/OOM or repeated reconciliation errors.
3. Upload a unique document, verify persistent chunk count and nonempty numerical embeddings, retrieve the expected passage for a held-out query, and generate a nonempty answer with the matching document citation. Also test empty corpus, absent model, duplicate upload, invalid file and oversize input.
4. Restart API/Ollama/DB pods one at a time and confirm documents, vectors, cached models, experiment metadata and artifacts survive. Do not use cluster deletion as a persistence test.
5. Execute a real training job, inspect its completion logs, metric values and parameters in MLflow, download a model artifact and invoke a prediction using the registered version. Compare at least two runs using fixed data/splits.
6. Show development → staging promotion of a known image/model pair, validate readiness/prediction, then demonstrate rollback to a known previous release. Document what is deployed in production and what remains deliberately scaled down.
7. Exercise a controlled application error; find its request ID in native logs. Check CPU/RAM during simultaneous index/chat/training activity and keep measured headroom.
8. Verify inference/vector endpoints have project-only visibility, credentials never appear in UI/logs/manifests, model cloud mode is disabled, and external services require no API keys for the baseline.

Remaining uncertainties requiring implementation-time checks: actual model latency on this CPU; exact usable memory under concurrent OpenSearch/build activity; available host disk space; MLflow image/version and DB driver availability; installed portal TechDocs frontend behavior; workflow-plane-to-project connectivity; GPU hardware/device exposure. They do not prevent delivering the small CPU RAG/ML development platform, but they must not be represented as already validated features.
