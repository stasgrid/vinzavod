//! factory-engine: serves /api/changes on a loopback port for the portal.
//!
//! Usage: factory-engine [-listen 127.0.0.1:8793] [-data DIR] [-tasks DIR]
//!                       [-software-factory http://127.0.0.1:8792]
//! DIR holds `records/` (change requests), `workspace/` (rules repository,
//! tickets, regulations), `process/` (event logs and BPMN models) and
//! `workflows/` (MCP registry, secrets.env, workflow repository, executions)
//! and `mcp/` (access keys of the center's own MCP server at /mcp);
//! demo data is created when it is missing.
//! `-tasks` points at the Python engine's data directory, served read-only.

use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::Arc;

use change_factory::CodexModel;
use factory_engine::{Engine, demo};

fn fatal(message: &str) -> ! {
    tracing::error!("{message}");
    std::process::exit(1)
}

fn flag(args: &[String], name: &str, default: &str) -> String {
    args.iter()
        .position(|a| a.trim_start_matches('-') == name)
        .and_then(|i| args.get(i + 1).cloned())
        .or_else(|| {
            args.iter().find_map(|a| {
                a.trim_start_matches('-')
                    .strip_prefix(&format!("{name}="))
                    .map(String::from)
            })
        })
        .unwrap_or_else(|| default.to_owned())
}

#[tokio::main]
async fn main() {
    tracing_subscriber::fmt().with_target(false).init();
    let args: Vec<String> = std::env::args().skip(1).collect();
    let listen: SocketAddr = flag(&args, "listen", "127.0.0.1:8793")
        .parse()
        .unwrap_or_else(|_| fatal("listen must be an IP address and port"));
    if !listen.ip().is_loopback() {
        fatal("listen must be a loopback address");
    }
    let data = PathBuf::from(flag(&args, "data", "data/changes"));
    match factory_engine::admins() {
        Some(list) => tracing::info!("administrators: {}", list.join(", ")),
        None => {
            tracing::warn!("FACTORY_ADMINS is not set: every signed-in user administers the center")
        }
    }
    // The egress policy, read once and handed to everything that sends requests.
    let egress = factory_engine::egress::Egress::from_env();
    if egress != factory_engine::egress::Egress::Strict {
        tracing::warn!("FACTORY_EGRESS=allow-loopback: workflows may call loopback services");
    }
    let workspace = data.join("workspace");
    demo::seed(&workspace).unwrap_or_else(|e| fatal(&e));
    // Without the Codex CLI the engine still serves everything but the
    // change factory and the designer, which say the model is not connected.
    let (model, designer): (
        Arc<dyn change_factory::Model>,
        Arc<dyn factory_engine::workflows::Designer>,
    ) = match CodexModel::locate() {
        Ok(model) => {
            let model = Arc::new(model);
            (model.clone(), model)
        }
        Err(e) => {
            tracing::warn!("{e}: the change factory and the designer are unavailable");
            let unavailable = Arc::new(factory_engine::Unavailable(e));
            (unavailable.clone(), unavailable)
        }
    };
    let engine = Engine::new(data.join("records"), workspace, model).unwrap_or_else(|e| fatal(&e));
    factory_engine::process::seed_demo(&data).unwrap_or_else(|e| fatal(&e));
    let process = factory_engine::process::router(data.clone()).unwrap_or_else(|e| fatal(&e));
    let software = flag(&args, "software-factory", "");
    let software = (!software.is_empty()).then_some(software);
    let improvements = factory_engine::improvements::router(data.clone(), engine.clone(), software)
        .unwrap_or_else(|e| fatal(&e));
    let workflows = factory_engine::workflows::router_with_egress(
        data.clone(),
        engine.clone(),
        designer,
        egress,
    )
    .unwrap_or_else(|e| fatal(&e));
    let app = engine
        .clone()
        .router()
        .merge(process)
        .merge(improvements)
        .merge(workflows)
        .merge(factory_engine::process_map::router(data.clone()))
        .merge(factory_engine::delivery::router(data.clone(), egress))
        .merge(factory_engine::templates::router(data.clone()).unwrap_or_else(|e| fatal(&e)));
    #[cfg(feature = "prototype-autopilot")]
    let app = app.merge(factory_engine::autopilot::router());
    // The factory as an MCP server: tools route into the API assembled above.
    let mcp =
        factory_engine::mcp_server::router(data.clone(), app.clone()).unwrap_or_else(|e| fatal(&e));
    let mut app = app.merge(mcp);
    // Scheduled workflows and waits: checked once a minute; old executions
    // pruned hourly (FACTORY_EXECUTIONS_DAYS, 90 by default). `-scheduler off`
    // for a second engine on a copy of the data (backup verification).
    let keep_days: u64 = std::env::var("FACTORY_EXECUTIONS_DAYS")
        .ok()
        .and_then(|d| d.parse().ok())
        .filter(|d| *d > 0)
        .unwrap_or(90);
    if flag(&args, "scheduler", "on") == "off" {
        tracing::info!("scheduler off: no scheduled runs, wakes or pruning");
    } else {
        let (schedule_root, schedule_engine) = (data.clone(), engine.clone());
        tokio::spawn(async move {
            let mut tick = tokio::time::interval(std::time::Duration::from_secs(60));
            let mut minute: u64 = 0;
            loop {
                tick.tick().await;
                let (root, engine) = (schedule_root.clone(), schedule_engine.clone());
                let prune = minute.is_multiple_of(60);
                minute += 1;
                let _ = tokio::task::spawn_blocking(move || {
                    let now = std::time::SystemTime::now()
                        .duration_since(std::time::UNIX_EPOCH)
                        .unwrap_or_default()
                        .as_millis() as u64;
                    // The runs go on in their own threads; the tick does not wait.
                    drop(factory_engine::workflows::run_schedules(
                        &root, engine, egress, now,
                    ));
                    if prune {
                        let removed =
                            factory_engine::workflows::prune_executions(&root, keep_days, now);
                        if removed > 0 {
                            tracing::info!(
                                "pruned {removed} executions older than {keep_days} days"
                            );
                        }
                    }
                })
                .await;
            }
        });
    }
    let tasks = flag(&args, "tasks", "");
    if !tasks.is_empty() {
        tracing::info!("serving tasks read-only from {tasks}");
        app = app.merge(factory_engine::tasks::router(PathBuf::from(tasks)));
    }
    let app = factory_engine::protect(app);
    let listener = tokio::net::TcpListener::bind(listen)
        .await
        .unwrap_or_else(|e| fatal(&format!("listen {listen}: {e}")));
    tracing::info!("factory-engine listening on http://{listen}");
    axum::serve(listener, app)
        .await
        .unwrap_or_else(|e| fatal(&e.to_string()));
}
