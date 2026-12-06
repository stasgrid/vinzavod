# Vinzavod

![Vinzavod process automation control center](assets/vinzavod-cover.svg)

Vinzavod helps teams trace how work moves between departments, find delays and decide what to automate. The built-in support request log lets you explore handoffs, compare real cases with a process model and inspect where the two diverge.

[Quick start](#quick-start) · [Software factory](#software-factory) · [Architecture (Russian)](docs/ARCHITECTURE-CENTER.ru.md) · [Operations guide (Russian)](docs/RUNBOOK.ru.md)

## Quick start

The process analysis demo uses Git, Rust and Cargo. The engine build currently stops in the Rust agent-runtime crate. Once the engine builds, use the commands below to run the two-process demo.

From the repository root, build both binaries and start the engine in one terminal.

```bash
cargo build --manifest-path rust/Cargo.toml --release --locked -p factory-engine -p factory-web
./rust/target/release/factory-engine -data ./data/changes -tasks ./data
```

In a second terminal, start the portal from the same directory.

```bash
./rust/target/release/factory-web \
  -changes-backend http://127.0.0.1:8793 \
  -reads-backend http://127.0.0.1:8793
```

Open the [live map](http://127.0.0.1:8787/map) and select the demo support request log. The portal uses Russian labels. The engine creates sample data on its first run.

| Portal view | What to try |
| --- | --- |
| Live map · `/map` | Select a log, follow handoffs between teams and inspect a finding on the map. |
| Process mining · `/process` | Compare events with a BPMN model, identify repeated steps and estimate time lost. |
| Automations · `/automations` | Choose a template, configure its steps and inspect its execution history. |
| Changes · `/changes` | Draft a rule change, test it against requests and submit it for approval. |

## Software factory

With the Python API and integrations configured, you can turn a task into a running service. From the control center, save a task as a draft or start a development cycle. Single-agent mode opens one OpenHands conversation. Swarm mode splits the work among architecture, backend, frontend and review roles. Open a conversation from the task to follow its progress. You can also select Codex when starting a draft manually.

The local OpenHands Qwen-4 profile connects to an OpenAI-compatible endpoint configured for 122,880 input tokens and 8,192 output tokens. OpenHands returns source files. The factory checks the generated service in a Kata sandbox before building its container image. After approval, the factory deploys to OpenChoreo, where the same release can move through `development`, `staging` and `production`. See the [factory setup and release guide (Russian)](docs/SOFTWARE-FACTORY.ru.md).

| Integration | Role | Implementation |
| --- | --- | --- |
| OpenHands | Runs Qwen roles and records their conversations in Agent Canvas. | [OpenHands role adapter](agent_runtime/qwen_role.py) |
| Agent roles and models | Assign work to roles and call the selected model. | [Role orchestration](factory/swarm.py) · [Model providers](factory/model.py) |
| Kata Agent Sandbox | Allocates isolated sandboxes and checks the application's HTTP responses before the build. | [Sandbox lifecycle](factory/kata_claims.py) · [Application checks](factory/sandbox_checks.py) |
| OpenChoreo | Creates project, component and workload resources, binds a release to its environment and checks availability. | [Deployment](factory/cluster.py) · [Promotion checks](factory/devops.py) |
| PostgreSQL | Provisions a database for applications that request the PostgreSQL profile. | [Database resources](factory/postgres.py) |

The factory generates application manifests at release time. The portal and Rust engine have their own [Kubernetes manifest](deploy/k8s/software-factory.yaml).

### Local integration environment

| Component | Setup and examples |
| --- | --- |
| OpenChoreo 1.3.3 | [k3d setup](infra/openchoreo/README.md) · [AI/ML platform and SSO](infra/openchoreo/platform) · [Demo and release promotion](infra/demo-openchoreo/README.md) |
| E2B Embed | [KVM host, Compose services and factory integration](infra/e2b/README.md) |
| OpenHands SDK 1.62.0 | [Standalone adapter](agent_runtime/README.md) · [Ollama environment example](agent_runtime/runtime.env.example) · [Dependencies](requirements-agent.txt) |

The standalone SDK adapter also runs with `python -m agent_runtime`.

## Project layout

- [Rust binaries](rust/bins) and [libraries](rust/crates) serve the portal, model processes and execute automations.
- [HTML, CSS and JavaScript](static) provide the interface embedded in the portal binary at build time.
- The [Python pipeline](factory/pipeline.py) coordinates code generation, sandbox verification and deployment.
- [Deployment files](deploy) and the [operations guide (Russian)](docs/RUNBOOK.ru.md) cover containers, Kubernetes and systemd user services.

## Checks

Run the Rust workspace tests, including the release harness, from the repository root.

```bash
cargo test --manifest-path rust/Cargo.toml --locked --workspace
```

The [Rust CI script](rust/ci.sh) also checks formatting, runs Clippy and audits dependencies. It requires `rustfmt`, `clippy` and `cargo-audit`.
