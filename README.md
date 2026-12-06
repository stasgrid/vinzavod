# Vinzavod

Vinzavod is a software factory for turning a task description into a deployed service. Its control center shows the task moving through development, a Kata sandbox, code review, image build and release to OpenChoreo. Each station shows the evidence available for that task, such as an OpenHands conversation, HTTP check results, a source diff or deployment logs.

The included accounting service is a small example you can run on its own. It compares expected and received documents by counterparty and document number, flags missing documents and amount differences, and accepts CSV and XLSX registers. [Example source and API contract](examples/missing-documents)

## Run the control center locally

Use Linux with Git, Python 3.13 and Rust with Cargo (tested with Rust 1.100.1). From the repository root, install the API dependencies and build the three Rust binaries.

```bash
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cargo build --manifest-path rust/Cargo.toml --release --locked \
  -p factory-web -p factory-engine -p factory-harness
```

Open three terminals in the repository root. Start the Python task API in the first.

```bash
.venv/bin/python -m uvicorn factory.app:app --host 127.0.0.1 --port 8792
```

Start the Rust engine in the second. It reads tasks from the API's data directory and creates the sample process data on first launch.

```bash
./rust/target/release/factory-engine -listen 127.0.0.1:8793 \
  -data ./data/changes -tasks ./data -software-factory http://127.0.0.1:8792
```

Start the browser portal in the third.

```bash
./rust/target/release/factory-web -listen 127.0.0.1:8787 \
  -backend http://127.0.0.1:8792 \
  -changes-backend http://127.0.0.1:8793 \
  -reads-backend http://127.0.0.1:8793
```

Open the [control center](http://127.0.0.1:8787/). The interface is in Russian. Use **Поставить задачу** to save a draft. Saving and reopening a draft works before you connect a model or cluster. The [live process map](http://127.0.0.1:8787/map) is a separate view of the sample event log. The portal also serves process mining at `/process`, workflows at `/automations` and rule changes at `/changes`.

## Follow a task through the factory

| Station | What happens |
| --- | --- |
| Order desk | The operator describes the service and saves a draft. **Запустить цикл** starts the release harness in single-agent or swarm mode. |
| Design office | For a new draft, the harness selects the OpenHands `Qwen-4` profile. The agent returns source files. In swarm mode, analyst, server, interface and reviewer roles contribute to the task. Conversation links appear as they are created. |
| Quality control | Kata starts the generated service. The checks require a successful health response and a nonempty HTML page at the root. The accounting scenario also submits a reconciliation request and checks the expected discrepancy of RUB 3,000.00. |
| Review and build | The workspace exposes the generated files, Git diff and downloadable patch. The manual path waits for approval. The harness can approve and build when its checks pass for the verified source revision. |
| Release dispatch | The factory builds the container image and deploys it to the OpenChoreo development environment. Promotion to staging and production checks the previous environment and image. The task API can retrieve pod logs for a running deployment. |

Generation and release require additional services. The Qwen adapter checks that Agent Canvas has a profile named `Qwen-4` and that the local inference endpoint at `127.0.0.1:18084/v1` advertises `qwen4-35b-a3b`. Sandbox checks need Kubernetes Agent Sandbox with Kata. Image build and deployment need the configured container tooling and OpenChoreo cluster. The systemd units under `ops/` include installation-specific paths. [Model profile checks](agent_runtime/qwen_role.py) · [Kata resources](deploy/k8s/kata-validation.yaml) · [Release logic](factory/release_harness.py) · [OpenChoreo integration](factory/cluster.py)

To try the accounting service independently, run `python3.13 examples/missing-documents/app.py` and open [localhost:8080](http://127.0.0.1:8080/).

## December 7, 2026 runtime snapshot

The running installation used the Python API and Rust engine from one checkout and the web portal from another. The [API and engine source snapshot](https://github.com/stasgrid/vinzavod/tree/1585616ab7cb39ceb5b592c943dd0118104793eb) preserves the first checkout's source files and Cargo lockfile. The [portal and release harness sources](https://github.com/stasgrid/vinzavod/tree/402ebe95123116525b123153d12bc760b15c3e43/rust/bins) are in the portal checkout.

For the exact Linux x86-64 executables, use the [runtime release](https://github.com/stasgrid/vinzavod/releases/tag/runtime-2026-12-07). It contains copies of the running engine and portal, the installed release harness and their SHA-256 checksums. Download all four assets into one directory and run `sha256sum -c SHA256SUMS`. Fresh source builds can produce different binary hashes. The quick start above builds all three components from this repository.

## Verification

Run the tests for the task API, accounting example and the three Rust components used in the control center.

```bash
.venv/bin/python -m pip install pytest
.venv/bin/python -m pytest -q tests examples/missing-documents/test_app.py
cargo test --manifest-path rust/Cargo.toml --locked \
  -p factory-engine -p factory-web -p factory-harness
```

The workspace also contains experimental crates. A full `cargo test --workspace` includes the unfinished Rust `agent-runtime` crate, which currently fails to compile. The running factory uses the [Python orchestration pipeline](factory/pipeline.py).
