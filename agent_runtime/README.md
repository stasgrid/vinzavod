# OpenHands generation adapter

Uses `openhands-sdk==1.62.0`, not the legacy OpenHands CLI or a generated template.
The backend environment stays independent. Python 3.12 is installed in `.venv-agent`.

```sh
# From the repository root, create the independent agent environment.
uv venv --python 3.12 .venv-agent
# For a fresh installation:
cp -n agent_runtime/runtime.env.example agent_runtime/runtime.env
uv pip install --python .venv-agent/bin/python -r requirements-agent.txt
```

With the Kubernetes Ollama service available, start this bridge in a dedicated terminal at the repository root:

```sh
.venv-agent/bin/python -m agent_runtime.ollama_bridge
```

In a second terminal at the repository root, run the included example with an empty workspace:

```sh
set -a
. agent_runtime/runtime.env
set +a
run_dir=$(mktemp -d)
mkdir "$run_dir/workspace"
.venv-agent/bin/python -m agent_runtime agent_runtime/examples/prompt.txt "$run_dir/workspace" "$run_dir/result.json"
```

The three arguments are file/directory paths, not prompt text. Exit 0 publishes
OUTPUT_FILE atomically as JSON `{name:"OpenHands",model:"openai/qwen3:4b-instruct",files:[{path,content}],validation:{...}}`.
Logs use stderr. Nonzero exit means no successful result; never consume an old
output file after a failed process. WORKSPACE must be exclusively owned by the
caller and have no existing app.py/Dockerfile/index.html targets. The CLI does not
automatically source runtime.env; the backend must load it into the child environment.

Python interface, **inside the agent environment**:

```python
from pathlib import Path
from agent_runtime import generate
result = generate(prompt, Path(workspace), log)
```

`generate` starts a private SDK worker with the same Python executable, enforces a
wall-clock limit, validates output, tests it in a sandbox, and then writes the files.
It raises on failure; there is no canned-app fallback. SDK bookkeeping is ephemeral.
Default `FACTORY_AGENT_MODE=structured` uses a real Agent/Conversation with no
tools, asking Ollama to enforce a JSON schema. Its internal files object is keyed
by filename (required app.py, optional index.html); the public files value is a list.
The adapter adds a trusted managed Dockerfile after model generation, and returns
`packaging:"managed"`. Only the application source comes from the model. This
prevents a model escaping Dockerfile newlines from breaking otherwise valid apps.
This avoids weak models silently emitting invalid native tool calls. Optional
`FACTORY_AGENT_MODE=tools` uses one write-only in-memory bundle-submission tool.
Both modes disable all SDK default tools: no shell, file editor, browser, MCP,
or workspace-reading capability.
The SDK runs with an explicit short-context override for this narrow 8K file-only
task; it does not have the context requirements of general repository agents.

## Model/backend configuration

- `FACTORY_LLM_BACKEND=ollama` explicitly attests this is a local Ollama backend.
- `FACTORY_LLM_BASE_URL=http://127.0.0.1:11436/v1` is the development bridge.
- `FACTORY_LLM_MODEL=qwen3:4b-instruct` (the `openai/` prefix in results is LiteLLM routing,
  not use of OpenAI's service).
- `FACTORY_AGENT_TIMEOUT=600` seconds for SDK worker, allowed 10..900.
- `FACTORY_AGENT_MAX_ITERATIONS=4`, allowed 1..12.
- Docker commands have separate 30-second limits; remote bridges get 45 seconds.
  Docker cleanup gets 10 seconds.

The bridge forwards only model-list and JSON chat endpoints to Kubernetes Ollama
using `docker exec k3d-openchoreo-server-0 wget`. The existing cluster service is
`10.43.71.185:11434`; this development bridge must be updated if that service IP
changes. `/v1/chat/completions` is translated to native `/api/chat` to enforce
`think=false`, `num_ctx=8192`, `num_predict=2500`. Only factory requests use these
options. There is no host Ollama. The bridge binds loopback only and logs neither
prompts nor credentials. It is supervised by the enabled user service `factory-ollama-bridge.service`.
The service source lives beside this README; user systemd links it from there.
Check it with `systemctl --user is-active factory-ollama-bridge.service`.
The parent software-factory service was not restarted. A parent-provided loopback Ollama proxy can replace it.

`install_local_model.py` downloads qwen3:1.7b by default, or qwen3:4b-instruct
with `FACTORY_INSTALL_MODEL=4b-instruct`, through host DNS and
streams hash-verified blobs into the existing `/models` volume. This bypasses the
observed Kubernetes registry DNS failure. Model weights are not stored in this repo.
The local port 8080 model proxy was discovered but not used: its upstream billing
was unverified. External paid APIs are neither configured nor a fallback.

## Validation and sandbox boundary

Allowed output: app.py, Dockerfile, optional index.html; maximum total 96000 UTF-8
bytes. Python syntax and imports are checked statically without importing or
executing the program. Only standard-library imports are accepted. Dynamic imports
are not a security boundary; isolation is enforced by the runtime sandbox.
Dockerfile accepts a deliberately restricted Python 3.12 alpine packaging language,
with no RUN/ADD/ENTRYPOINT or download instructions. The validator does not build it.

Default validation requires cached `python:3.12-alpine` (`docker pull` it first).
It starts a fixed trusted harness in Docker with no network, no capabilities,
non-root UID, read-only root, 16 MB tmpfs, 128 MB RAM, one CPU, 32-process limit,
and no host mounts or Docker socket. Generated files enter over stdin and are
executed only inside that sandbox. A real HTTP GET on `/health` must return 200.
The container is removed on success or failure. Generated stdout/stderr are suppressed.

This verifies startup and health, not full satisfaction of every product requirement.
Generated code remains untrusted when subsequently deployed; deployment infrastructure
must retain suitable isolation. Validation does not provide a VM-level isolation claim.
No generated Python is executed on the host. Files are written only after validation;
existing targets and symlinks/hardlinks are refused rather than overwritten.

## Substrate remote validation contract

Set `FACTORY_SANDBOX_COMMAND` to a JSON array of **trusted bridge executable** args:

```sh
FACTORY_SANDBOX_COMMAND='["/absolute/path/to/substrate-bridge", "validate"]'
```

The command receives a single JSON document on stdin:

```json
{"version":1,"files":[{"path":"app.py","content":"..."},{"path":"Dockerfile","content":"..."}],"image":"python:3.12-alpine","port":8080,"health_path":"/health","timeout_seconds":20}
```

It must create an isolated remote sandbox, transfer files there, run `python app.py`,
probe /health on port 8080, clean up, and return only:

```json
{"ok":true,"health_status":200}
```

Other responses/nonzero exit/timeouts fail closed. No shell interpolation is used.
The bridge is a trusted infrastructure boundary and must never execute app.py locally.
The supplied runtime.env selects the real Substrate gVisor validator:
`["/usr/bin/python3","/home/stanislavgrid/software-factory/substrate/validate.py"]`.
The adapter smoke test through this bridge passed. Its checked response is returned
as `validation` in generate/CLI JSON, preserving runtime, actor, and atespace.
Logs identify that sandbox runtime/actor. OpenHands itself runs on the host with
no generated-code execution capability; the generated app executes in gVisor.
Unset FACTORY_SANDBOX_COMMAND to use Docker instead.
OpenChoreo deploy/promote operations belong to the parent backend, outside this module.

## Verification

```sh
FACTORY_RUN_DOCKER_TESTS=1 OPENHANDS_SUPPRESS_BANNER=1 LITELLM_LOCAL_MODEL_COST_MAP=True \
  .venv-agent/bin/python -m pytest agent_runtime/tests -q
```

Tests include the actual SDK Agent/Conversation with a controlled HTTP provider,
rejected traversal followed by corrected tool output, configuration guards,
workspace link protection, CLI failures, remote sandbox evidence, and real Docker
health/read-only-root checks. The controlled-provider test is not evidence of
local-model generation quality; status.json records live generation separately.

Ollama memory is overridden only on `default/ollama-development` ReleaseBinding
via `componentTypeEnvironmentConfigs.resources.limits.memory=4608Mi`. A 6Gi
override exceeded the namespace 7Gi quota with 2304Mi reserved by other workloads.
The 4608Mi rollout succeeded; no global component type or quota was changed.

Diagnostic finding: qwen3:4b-instruct generated a valid greeting application, but
its model-authored Dockerfile used literal escaped newline text. Managed Docker
packaging removes this failure. The dedicated bridge enforces the shared pure
JSON schema from protocol.py for every no-tools chat call; it does not depend
on LiteLLM forwarding the format parameter. Private response capture is disabled
in runtime.env and must remain disabled for normal user requests.

Verified live example: `examples/hello-prompt.txt` -> `examples/result.json` and
`examples/generated/`. Real SDK + local qwen3:4b-instruct + Substrate gVisor
`check-20910260da1e407c880a` returned HTTP 200. Written app.py and Dockerfile
match result JSON byte-for-byte. Full test suite: 34 passed, one upstream LiteLLM
event-loop deprecation warning. status.json contains the timestamp and evidence.

## Failure artifacts and recovery

Before each sandbox submission the adapter atomically writes a mode-0600
`WORKSPACE.parent / "failed-candidate.json"`, outside the build context.
The caller must exclusively own this trusted parent directory. The file contains
`name`, `model`, `status`, `files`, `validation`, `attempts`, and retry counters.
Each failed attempt includes its actual candidate files and bounded private
stdout/stderr in `attempts[i].diagnostics`. Do not expose this raw diagnostic
object in public logs: it can contain generated text, traceback contents, or
sensitive user input. Parent code can expose reviewed candidate files separately.
Only classified error codes/categories appear in CLI logs.

Failure exits nonzero, publishes no success OUTPUT_FILE, and leaves generated
service files outside WORKSPACE until successful validation. Python callers can
catch `agent_runtime.adapter.GenerationFailure` and inspect `.candidate_path`,
`.code`, and `.category`. A clean success removes the temporary candidate artifact;
a success following retry/repair retains it with `status=recovered` or `repaired`.

`FACTORY_SANDBOX_MAX_RETRIES=2` allows two fresh-actor retries of the SAME candidate
only for explicit `actor_unavailable` or infrastructure command timeout errors.
`FACTORY_AGENT_MAX_REPAIRS=1` allows one additional SDK generation only for an
explicit `app_exit` or `health_timeout`. All model passes and retries share the
configured generation deadline. Unknown failures are preserved and fail closed.
Success JSON includes `repair_attempts` and `infrastructure_retries` counters.
No code is hand-patched and no canned application is substituted.

A remote bridge may exit nonzero while returning a diagnostic JSON object on
stdout, for example `{"ok":false,"error":{"kind":"app_exit","stderr":"..."}}`.
The adapter also recognizes the trusted actor's exact strings "Generated app
exited before health check" and "Generated app health check timed out". Actor
resume errors are infrastructure failures. A generic HTTPError alone is unknown
and never triggers speculative model repair. The Substrate owner controls its
per-call error-body forwarding; this adapter never reads a global last-error
file because concurrent validations could attribute it to the wrong candidate.

The current real Substrate protocol (`substrate/ERROR_PROTOCOL.md`) uses JSON
on stderr with nonzero exit, and is supported directly: application/app_exited
normalizes to app/app_exit; application/health_timeout permits repair;
runtime/actor_resume_failed retries a fresh actor; runtime stage timeouts are
infrastructure; validation/invalid_payload is a configuration failure. Private
actor metadata and response diagnostics are retained without public traceback logs.

Latest verification: 50 tests passed (one upstream LiteLLM deprecation warning).
A real complex app was preserved after a validation failure; isolated Docker
execution confirmed AttributeError at self.end(). One actual SDK repair using
that existing candidate and captured traceback retained the invalid calls and
was rejected by real Substrate application/health_timeout. Its private source and
proof are in examples/complex-investigation/repaired/failed-candidate.json and
outcome.json. No successful result was published for that repair. Earlier
standalone generation and parent portal task e25c2a1ce185 validated successfully.
