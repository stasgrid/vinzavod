//! Process mining API (/api/process/*): event logs and regulated BPMN models
//! are stored on disk; every number is computed locally by the
//! process-mining crate (no model sees raw log values).

use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use axum::extract::{DefaultBodyLimit, Path as UrlPath, Query, State};
use axum::http::{StatusCode, header};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use process_mining::{
    BpmnModel, CsvMapping, EventLog, align, alignment_fitness, dfg, handoffs, inductive_miner,
    performance, precision, token_replay, variants,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

/// Uploads larger than this are refused.
const MAX_UPLOAD: usize = 50 * 1024 * 1024;
/// Distinct traces aligned per request; larger logs report token replay only.
const ALIGN_LIMIT: usize = 500;

struct Store {
    logs: PathBuf,
    models: PathBuf,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct LogMeta {
    id: String,
    name: String,
    created_at: u64,
    cases: usize,
    events: usize,
    activities: usize,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct ModelMeta {
    id: String,
    name: String,
    created_at: u64,
    tasks: usize,
    lanes: Vec<String>,
}

pub fn router(root: PathBuf) -> Result<Router, String> {
    let store = Store {
        logs: root.join("process/logs"),
        models: root.join("process/models"),
    };
    for dir in [&store.logs, &store.models] {
        std::fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    }
    Ok(Router::new()
        .route("/api/process/logs", get(list_logs).post(upload_log))
        .route("/api/process/logs/{id}/overview", get(overview))
        .route("/api/process/logs/{id}/discovery", get(discovery))
        .route("/api/process/logs/{id}/model.bpmn", get(discovered_bpmn))
        .route("/api/process/logs/{id}/conformance", get(conformance))
        .route("/api/process/models", get(list_models).post(upload_model))
        .route("/api/process/models/{id}", get(model_xml))
        .layer(DefaultBodyLimit::max(MAX_UPLOAD))
        .with_state(Arc::new(store)))
}

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

fn detail(status: StatusCode, message: &str) -> Response {
    (status, Json(json!({"detail": message}))).into_response()
}

fn valid_id(id: &str) -> bool {
    (1..=40).contains(&id.len())
        && id
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

fn new_id() -> Result<String, String> {
    let mut bytes = [0u8; 8];
    std::fs::File::open("/dev/urandom")
        .and_then(|mut f| std::io::Read::read_exact(&mut f, &mut bytes))
        .map_err(|e| format!("/dev/urandom: {e}"))?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}

fn write_atomic(path: &Path, bytes: &[u8]) -> Result<(), String> {
    let tmp = path.with_extension("tmp");
    std::fs::write(&tmp, bytes)
        .and_then(|_| std::fs::rename(&tmp, path))
        .map_err(|e| format!("{}: {e}", path.display()))
}

impl Store {
    fn save_log(&self, id: &str, name: &str, log: &EventLog) -> Result<LogMeta, String> {
        let activities: BTreeSet<&str> = log
            .cases
            .iter()
            .flat_map(|c| &c.events)
            .map(|e| e.activity.as_str())
            .collect();
        let meta = LogMeta {
            id: id.to_owned(),
            name: name.to_owned(),
            created_at: now(),
            cases: log.cases.len(),
            events: log.cases.iter().map(|c| c.events.len()).sum(),
            activities: activities.len(),
        };
        write_atomic(
            &self.logs.join(format!("{id}.log.json")),
            &serde_json::to_vec(log).map_err(|e| e.to_string())?,
        )?;
        write_atomic(
            &self.logs.join(format!("{id}.meta.json")),
            &serde_json::to_vec(&meta).map_err(|e| e.to_string())?,
        )?;
        Ok(meta)
    }

    fn log(&self, id: &str) -> Option<EventLog> {
        if !valid_id(id) {
            return None;
        }
        serde_json::from_slice(&std::fs::read(self.logs.join(format!("{id}.log.json"))).ok()?).ok()
    }

    fn save_model(&self, id: &str, xml: &str, model: &BpmnModel) -> Result<ModelMeta, String> {
        let meta = ModelMeta {
            id: id.to_owned(),
            name: model
                .process_name
                .clone()
                .unwrap_or_else(|| "Модель без названия".into()),
            created_at: now(),
            tasks: model
                .net
                .transitions
                .iter()
                .filter(|t| t.label.is_some())
                .count(),
            lanes: model.lane_names.clone(),
        };
        write_atomic(&self.models.join(format!("{id}.bpmn")), xml.as_bytes())?;
        write_atomic(
            &self.models.join(format!("{id}.meta.json")),
            &serde_json::to_vec(&meta).map_err(|e| e.to_string())?,
        )?;
        Ok(meta)
    }

    fn model_source(&self, id: &str) -> Option<String> {
        valid_id(id)
            .then(|| std::fs::read_to_string(self.models.join(format!("{id}.bpmn"))).ok())
            .flatten()
    }

    fn metas<T: for<'de> Deserialize<'de>>(dir: &Path) -> Vec<T> {
        std::fs::read_dir(dir)
            .into_iter()
            .flatten()
            .filter_map(|e| e.ok())
            .filter(|e| e.file_name().to_string_lossy().ends_with(".meta.json"))
            .filter_map(|e| serde_json::from_slice(&std::fs::read(e.path()).ok()?).ok())
            .collect()
    }
}

async fn blocking(work: impl FnOnce() -> Response + Send + 'static) -> Response {
    tokio::task::spawn_blocking(work)
        .await
        .unwrap_or_else(|_| detail(StatusCode::INTERNAL_SERVER_ERROR, "Расчёт прерван"))
}

async fn list_logs(State(store): State<Arc<Store>>) -> Response {
    blocking(move || {
        let mut metas: Vec<LogMeta> = Store::metas(&store.logs);
        metas.sort_by(|a, b| b.created_at.cmp(&a.created_at).then(a.id.cmp(&b.id)));
        Json(metas).into_response()
    })
    .await
}

#[derive(Deserialize)]
struct UploadQuery {
    name: Option<String>,
    case: Option<String>,
    activity: Option<String>,
    timestamp: Option<String>,
    resource: Option<String>,
}

async fn upload_log(
    State(store): State<Arc<Store>>,
    Query(query): Query<UploadQuery>,
    body: String,
) -> Response {
    blocking(move || {
        let mapping = CsvMapping {
            case: query.case.unwrap_or_else(|| "case_id".into()),
            activity: query.activity.unwrap_or_else(|| "activity".into()),
            timestamp: query.timestamp.unwrap_or_else(|| "timestamp".into()),
            resource: query
                .resource
                .filter(|r| !r.is_empty())
                .or_else(|| Some("resource".into())),
        };
        let log = match EventLog::from_csv(body.as_bytes(), &mapping) {
            Ok(log) => log,
            // the resource column is optional when it was not named explicitly
            Err(e) if e.contains("\"resource\"") => {
                match EventLog::from_csv(
                    body.as_bytes(),
                    &CsvMapping {
                        resource: None,
                        ..mapping
                    },
                ) {
                    Ok(log) => log,
                    Err(e) => return detail(StatusCode::UNPROCESSABLE_ENTITY, &e),
                }
            }
            Err(e) => return detail(StatusCode::UNPROCESSABLE_ENTITY, &e),
        };
        if log.cases.is_empty() {
            return detail(StatusCode::UNPROCESSABLE_ENTITY, "В журнале нет событий");
        }
        let id = match new_id() {
            Ok(id) => id,
            Err(e) => return detail(StatusCode::INTERNAL_SERVER_ERROR, &e),
        };
        let name = query
            .name
            .filter(|n| !n.trim().is_empty())
            .unwrap_or_else(|| "Журнал событий".into());
        match store.save_log(&id, name.trim(), &log) {
            Ok(meta) => (StatusCode::CREATED, Json(meta)).into_response(),
            Err(e) => detail(StatusCode::INTERNAL_SERVER_ERROR, &e),
        }
    })
    .await
}

fn not_found() -> Response {
    detail(StatusCode::NOT_FOUND, "Журнал не найден")
}

async fn overview(State(store): State<Arc<Store>>, UrlPath(id): UrlPath<String>) -> Response {
    blocking(move || {
        let Some(log) = store.log(&id) else { return not_found() };
        let found: Vec<Value> = variants(&log)
            .into_iter()
            .take(50)
            .map(|v| json!({"activities": v.activities, "cases": v.cases.len()}))
            .collect();
        let teams: Vec<Value> = handoffs(&log)
            .into_iter()
            .take(100)
            .map(|h| json!({"from": h.from, "to": h.to, "count": h.count, "cases": h.cases.len()}))
            .collect();
        Json(json!({"variants": found, "dfg": dfg(&log), "performance": performance(&log), "handoffs": teams}))
            .into_response()
    })
    .await
}

#[derive(Deserialize)]
struct NoiseQuery {
    noise: Option<f64>,
}

fn noise_of(query: &NoiseQuery) -> f64 {
    query.noise.unwrap_or(0.2).clamp(0.0, 0.9)
}

async fn discovery(
    State(store): State<Arc<Store>>,
    UrlPath(id): UrlPath<String>,
    Query(query): Query<NoiseQuery>,
) -> Response {
    blocking(move || {
        let Some(log) = store.log(&id) else { return not_found() };
        let tree = inductive_miner(&log, noise_of(&query));
        let replay = token_replay(&tree.to_petri_net(), &log);
        Json(json!({"tree": tree.to_string(), "model": tree, "fitness": replay.fitness, "fitting_cases": replay.fitting_cases}))
            .into_response()
    })
    .await
}

/// The discovered model as BPMN XML, annotated with frequencies and median
/// durations, for Stormbpmn and other modelers.
async fn discovered_bpmn(
    State(store): State<Arc<Store>>,
    UrlPath(id): UrlPath<String>,
    Query(query): Query<NoiseQuery>,
) -> Response {
    blocking(move || {
        let Some(log) = store.log(&id) else {
            return not_found();
        };
        let tree = inductive_miner(&log, noise_of(&query));
        let graph = dfg(&log);
        let documentation: BTreeMap<String, String> = graph
            .activities
            .iter()
            .map(|(activity, count)| (activity.clone(), format!("Событий в журнале: {count}")))
            .collect();
        let xml = BpmnModel::export(&tree, &documentation);
        (
            StatusCode::OK,
            [
                (
                    header::CONTENT_TYPE,
                    "application/xml; charset=utf-8".to_owned(),
                ),
                (
                    header::CONTENT_DISPOSITION,
                    format!("attachment; filename=\"{id}-as-is.bpmn\""),
                ),
            ],
            xml,
        )
            .into_response()
    })
    .await
}

#[derive(Deserialize)]
struct ModelQuery {
    model: String,
}

/// Aligns each distinct trace with the regulation and groups deviations.
async fn conformance(
    State(store): State<Arc<Store>>,
    UrlPath(id): UrlPath<String>,
    Query(query): Query<ModelQuery>,
) -> Response {
    blocking(move || {
        let Some(log) = store.log(&id) else { return not_found() };
        let Some(xml) = store.model_source(&query.model) else {
            return detail(StatusCode::NOT_FOUND, "Модель не найдена");
        };
        let model = match BpmnModel::from_xml(&xml) {
            Ok(model) => model,
            Err(e) => return detail(StatusCode::UNPROCESSABLE_ENTITY, &e),
        };
        let replay = token_replay(&model.net, &log);
        let found = variants(&log);
        let mut report = json!({
            "model": model.process_name,
            "token_fitness": replay.fitness,
            "unknown_events": replay.unknown_events,
        });
        let model_activities: BTreeSet<&str> = model.net.transitions.iter().filter_map(|t| t.label.as_deref()).collect();
        let log_activities: BTreeSet<&str> = log.cases.iter().flat_map(|c| &c.events).map(|e| e.activity.as_str()).collect();
        report["activities_outside_model"] = json!(log_activities.difference(&model_activities).collect::<Vec<_>>());
        report["model_activities_never_seen"] = json!(model_activities.difference(&log_activities).collect::<Vec<_>>());
        let lanes: BTreeSet<&str> = model.lane_names.iter().map(String::as_str).collect();
        if !lanes.is_empty() {
            let teams: BTreeSet<String> =
                log.cases.iter().flat_map(|c| &c.events).filter_map(|e| e.resource.clone()).collect();
            report["teams_outside_lanes"] = json!(teams.iter().filter(|t| !lanes.contains(t.as_str())).collect::<Vec<_>>());
        }
        if found.len() > ALIGN_LIMIT {
            report["fitting_cases"] = json!(replay.fitting_cases);
            report["note"] = json!(format!("Вариантов больше {ALIGN_LIMIT}: показан token replay без alignments"));
            return Json(report).into_response();
        }
        // deviation signature -> cases
        let mut deviations: BTreeMap<(Vec<String>, Vec<String>), usize> = BTreeMap::new();
        let mut fitting = 0;
        for variant in &found {
            let trace: Vec<&str> = variant.activities.iter().map(String::as_str).collect();
            let alignment = match align(&model.net, &trace) {
                Ok(alignment) => alignment,
                Err(e) => return detail(StatusCode::UNPROCESSABLE_ENTITY, &format!("Модель: {e}")),
            };
            if alignment.cost == 0 {
                fitting += variant.cases.len();
                continue;
            }
            let log_only: BTreeSet<String> =
                alignment.moves.iter().filter(|(l, m)| l.is_some() && m.is_none()).filter_map(|(l, _)| l.clone()).collect();
            let model_only: BTreeSet<String> =
                alignment.moves.iter().filter(|(l, m)| l.is_none() && m.is_some()).filter_map(|(_, m)| m.clone()).collect();
            *deviations.entry((log_only.into_iter().collect(), model_only.into_iter().collect())).or_default() +=
                variant.cases.len();
        }
        let mut grouped: Vec<Value> = deviations
            .into_iter()
            .map(|((log_only, model_only), cases)| json!({"log_only": log_only, "model_only": model_only, "cases": cases}))
            .collect();
        grouped.sort_by_key(|d| std::cmp::Reverse(d["cases"].as_u64().unwrap_or(0)));
        report["fitting_cases"] = json!(fitting);
        report["deviations"] = json!(grouped);
        match alignment_fitness(&model.net, &log) {
            Ok(fitness) => report["alignment_fitness"] = json!(fitness.log_fitness),
            Err(e) => return detail(StatusCode::UNPROCESSABLE_ENTITY, &format!("Модель: {e}")),
        }
        if found.len() <= 200 {
            report["precision"] = json!(precision(&model.net, &log).ok());
        }
        Json(report).into_response()
    })
    .await
}

async fn list_models(State(store): State<Arc<Store>>) -> Response {
    blocking(move || {
        let mut metas: Vec<ModelMeta> = Store::metas(&store.models);
        metas.sort_by(|a, b| b.created_at.cmp(&a.created_at).then(a.id.cmp(&b.id)));
        Json(metas).into_response()
    })
    .await
}

async fn upload_model(State(store): State<Arc<Store>>, body: String) -> Response {
    blocking(move || {
        let model = match BpmnModel::from_xml(&body) {
            Ok(model) => model,
            Err(e) => return detail(StatusCode::UNPROCESSABLE_ENTITY, &e),
        };
        let id = match new_id() {
            Ok(id) => id,
            Err(e) => return detail(StatusCode::INTERNAL_SERVER_ERROR, &e),
        };
        match store.save_model(&id, &body, &model) {
            Ok(meta) => (StatusCode::CREATED, Json(meta)).into_response(),
            Err(e) => detail(StatusCode::INTERNAL_SERVER_ERROR, &e),
        }
    })
    .await
}

async fn model_xml(State(store): State<Arc<Store>>, UrlPath(id): UrlPath<String>) -> Response {
    blocking(move || match store.model_source(&id) {
        Some(xml) => (
            [(header::CONTENT_TYPE, "application/xml; charset=utf-8")],
            xml,
        )
            .into_response(),
        None => detail(StatusCode::NOT_FOUND, "Модель не найдена"),
    })
    .await
}

/// Seeds the demo ticket lifecycle log and its regulation, unless present.
pub fn seed_demo(root: &Path) -> Result<(), String> {
    let store = Store {
        logs: root.join("process/logs"),
        models: root.join("process/models"),
    };
    for dir in [&store.logs, &store.models] {
        std::fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    }
    if store.log("demo-tickets").is_none() {
        store.save_log(
            "demo-tickets",
            "Обращения поддержки (демо)",
            &crate::demo::ticket_lifecycle(),
        )?;
    }
    if store.model_source("demo-regulation").is_none() {
        let xml = crate::demo::REGULATION_BPMN;
        let model = BpmnModel::from_xml(xml)?;
        store.save_model("demo-regulation", xml, &model)?;
    }
    Ok(())
}

/// An uploaded event log, for the improvement loop.
pub(crate) fn read_log(root: &Path, id: &str) -> Option<EventLog> {
    Store {
        logs: root.join("process/logs"),
        models: root.join("process/models"),
    }
    .log(id)
}

/// An uploaded BPMN model's source, for the improvement loop.
pub(crate) fn read_model(root: &Path, id: &str) -> Option<String> {
    Store {
        logs: root.join("process/logs"),
        models: root.join("process/models"),
    }
    .model_source(id)
}

/// Saves a log built elsewhere (workflow executions) as a new process log.
pub(crate) fn save_log(root: &Path, name: &str, log: &EventLog) -> Result<Value, String> {
    let store = Store {
        logs: root.join("process/logs"),
        models: root.join("process/models"),
    };
    std::fs::create_dir_all(&store.logs).map_err(|e| format!("{}: {e}", store.logs.display()))?;
    let meta = store.save_log(&new_id()?, name, log)?;
    serde_json::to_value(meta).map_err(|e| e.to_string())
}
