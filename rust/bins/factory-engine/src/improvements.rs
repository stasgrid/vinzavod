//! The improvement loop: insights from process mining come with a
//! recommendation (the lowest step of the automation ladder and a draft);
//! a user turns one into an improvement task with a measured baseline; an
//! approval, recorded with the approver, sends it to the right factory; the
//! same metric on a later log shows the effect. Numbers come only from the
//! process-mining crate.

use std::path::PathBuf;
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use axum::extract::{Path as UrlPath, Query, State};
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use process_mining::{BpmnModel, Insight, InsightKind, Metric, duration, insights, measure};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::{Engine, SubmitError};

/// What to do about an insight and where it goes.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Recommendation {
    /// rule_change, workflow, process_change or data_collection.
    pub mechanism: String,
    /// changes (change factory), software (software factory), regulation or data owner.
    pub factory: String,
    pub title: String,
    /// The request text sent to the factory, or the instruction to the owner.
    pub draft: String,
    /// Target value of the insight's metric.
    pub target: f64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TaskStatus {
    Proposed,
    /// Sent to the change or software factory.
    InFactory,
    /// Waiting for the regulation or data owner.
    AwaitingOwner,
    Measured,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Effect {
    pub log: String,
    pub before: f64,
    pub after: f64,
    pub delta: f64,
    pub cases_before: usize,
    pub cases_after: usize,
    /// Fewer than 30 cases on either side is too little to judge.
    pub enough_data: bool,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Improvement {
    pub id: String,
    pub log: String,
    pub model: Option<String>,
    pub insight: Value,
    pub recommendation: Recommendation,
    pub metric: Metric,
    pub baseline: f64,
    pub baseline_cases: usize,
    pub status: TaskStatus,
    pub created_at: u64,
    pub created_by: Option<String>,
    pub approved_at: Option<u64>,
    pub approved_by: Option<String>,
    pub change_id: Option<String>,
    pub software_task_id: Option<String>,
    pub effect: Option<Effect>,
    /// Who refined the recommended draft, if anyone.
    #[serde(default)]
    pub draft_edited_by: Option<String>,
    /// Where the brief went in the owning team's tools.
    #[serde(default)]
    pub delivery: Option<Delivery>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Delivery {
    /// tracker (an issue); later also merge_request.
    pub channel: String,
    pub team: String,
    /// What the team's tool answered (issue key, link).
    pub issue: Value,
    pub at: u64,
    pub by: Option<String>,
    /// Being sent right now (kept on disk, so a task is never sent twice).
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub pending: bool,
}

/// Every load-change-save of a task file goes under this lock (approval,
/// effect, delivery), so one never overwrites another's change.
pub(crate) static TASKS: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

pub(crate) fn load_task(root: &std::path::Path, id: &str) -> Option<Improvement> {
    valid_id(id).then_some(())?;
    serde_json::from_slice(
        &std::fs::read(root.join(format!("process/improvements/{id}.json"))).ok()?,
    )
    .ok()
}

pub(crate) fn save_task(root: &std::path::Path, task: &Improvement) -> Result<(), String> {
    if !valid_id(&task.id) {
        return Err("invalid id".into());
    }
    let path = root.join(format!("process/improvements/{}.json", task.id));
    let tmp = path.with_extension("tmp");
    std::fs::write(
        &tmp,
        serde_json::to_vec_pretty(task).map_err(|e| e.to_string())?,
    )
    .and_then(|_| std::fs::rename(&tmp, &path))
    .map_err(|e| format!("{}: {e}", path.display()))
}

const MIN_CASES: usize = 30;

/// The deterministic recommendation for an insight.
pub fn recommend(insight: &Insight, total_cases: usize) -> Recommendation {
    let share = |x: f64| format!("{:.0} %", x * 100.0);
    let owner = insight
        .owner
        .clone()
        .unwrap_or_else(|| "владелец процесса".into());
    match (&insight.kind, &insight.metric) {
        (InsightKind::Reassignment, Metric::HandoffShare { from, to }) => Recommendation {
            mechanism: "rule_change".into(),
            factory: "changes".into(),
            title: format!("Маршрутизировать сразу в «{to}»"),
            draft: format!(
                "Обращения, которые сейчас попадают в «{from}» и затем передаются в «{to}», направлять сразу в «{to}». \
                 По журналу так происходит в {} из {total_cases} кейсов ({}). Цель: передач «{from}» → «{to}» не остаётся.",
                insight.affected_cases,
                share(insight.baseline)
            ),
            target: 0.0,
        },
        (InsightKind::Bottleneck, Metric::TransitionMedian { from, to }) => Recommendation {
            mechanism: "workflow".into(),
            factory: "software".into(),
            title: format!("Workflow: ускорить переход «{from}» → «{to}»"),
            draft: format!(
                "Сделай сервис-автоматизацию (workflow), который ускоряет переход «{from}» → «{to}». Сейчас медиана ожидания \
                 {} в {} кейсах. Сервис принимает события процесса по вебхуку (JSON: case_id, activity, timestamp, resource), \
                 отслеживает кейсы, ожидающие после «{from}», и при ожидании дольше {} отправляет уведомление команде «{owner}», \
                 а при двойном превышении — эскалацию. Страница показывает кейсы в ожидании и историю уведомлений.",
                duration(insight.baseline as u64),
                insight.affected_cases,
                duration((insight.baseline / 2.0) as u64),
            ),
            target: (insight.baseline / 2.0).round(),
        },
        (InsightKind::Rework, Metric::RepeatShare { activity }) => Recommendation {
            mechanism: "process_change".into(),
            factory: "regulation".into(),
            title: format!("Сократить повторы «{activity}»"),
            draft: format!(
                "Разобрать причины повторов «{activity}» в {} кейсах ({}) вместе с командой «{owner}» и изменить регламент: \
                 добавить проверку перед «{activity}» или критерии готовности. Модель «как есть» выгружается в BPMN для Stormbpmn.",
                insight.affected_cases,
                share(insight.baseline)
            ),
            target: (insight.baseline / 2.0 * 1000.0).round() / 1000.0,
        },
        (InsightKind::PingPong, Metric::PingPongShare { a, b }) => Recommendation {
            mechanism: "process_change".into(),
            factory: "regulation".into(),
            title: format!("Критерии передачи между «{a}» и «{b}»"),
            draft: format!(
                "Работа возвращается между «{a}» и «{b}» в {} кейсах ({}). Договориться о критериях готовности при передаче \
                 (что должно быть заполнено, кто уточняет) и закрепить их в регламенте; пока договорённости нет — сигнал о \
                 возврате владельцу процесса (автоматизация «Сигнал о пинг-понге»).",
                insight.affected_cases,
                share(insight.baseline)
            ),
            target: (insight.baseline / 2.0 * 1000.0).round() / 1000.0,
        },
        (InsightKind::PerformerMismatch, Metric::PerformerShare { activity, team }) => {
            Recommendation {
                mechanism: "rule_change".into(),
                factory: "changes".into(),
                title: format!("Направлять «{activity}» в «{owner}»"),
                draft: format!(
                    "Шаг «{activity}» по регламенту выполняет «{owner}», а фактически «{team}» в {} кейсах ({}). Если регламент верен — \
                 изменить правило маршрутизации, чтобы шаг попадал в «{owner}»; если права практика — обновить регламент в Stormbpmn.",
                    insight.affected_cases,
                    share(insight.baseline)
                ),
                target: 0.0,
            }
        }
        (InsightKind::PerformerMismatch, Metric::OffLaneShare { activity, lane }) => {
            Recommendation {
                mechanism: "process_change".into(),
                factory: "regulation".into(),
                title: format!("Сверить регламент и журнал по шагу «{activity}»"),
                draft: format!(
                    "По регламенту «{activity}» выполняет «{lane}», а в журнале почти всегда указаны другие команды ({} кейсов). \
                 Либо регламент устарел — обновить его в Stormbpmn по модели «как есть», либо в событии записан получатель, а \
                 не исполнитель — поправить сопоставление полей в коннекторе (docs/specs/event-log-contract.ru.md).",
                    insight.affected_cases
                ),
                target: 0.0,
            }
        }
        (InsightKind::Stuck, Metric::EndShare { activity }) => Recommendation {
            mechanism: "process_change".into(),
            factory: "regulation".into(),
            title: format!("Разобрать кейсы, зависшие на «{activity}»"),
            draft: format!(
                "{} кейсов остановились на «{activity}» и давно не двигаются (например {}). Разобрать их с командой «{owner}»: \
                 закрыть или продвинуть; ввести контрольный срок на шаге и ежедневную сводку зависших кейсов (workflow по расписанию).",
                insight.affected_cases,
                insight.example_cases.join(", ")
            ),
            target: 0.0,
        },
        (InsightKind::DataGap, Metric::ActivityShare { activity }) => Recommendation {
            mechanism: "data_collection".into(),
            factory: "data".into(),
            title: format!("Фиксировать событие «{activity}»"),
            draft: format!(
                "Шаг регламента «{activity}» не встречается в журнале. Если шаг выполняется — начать записывать событие в \
                 источнике (коннектор по docs/specs/event-log-contract.ru.md); если нет — убрать шаг из регламента."
            ),
            target: 1.0,
        },
        _ => Recommendation {
            mechanism: "process_change".into(),
            factory: "regulation".into(),
            title: "Привести процесс и регламент в соответствие".into(),
            draft: format!(
                "{}. Решить с командой «{owner}»: закрепить фактический порядок в регламенте (выгрузить модель «как есть» в \
                 Stormbpmn) или убрать отклонение из практики.",
                insight.title
            ),
            target: 0.0,
        },
    }
}

struct Loop {
    root: PathBuf,
    tasks: PathBuf,
    engine: Arc<Engine>,
    software_factory: Option<String>,
    http: reqwest::Client,
}

pub fn router(
    root: PathBuf,
    engine: Arc<Engine>,
    software_factory: Option<String>,
) -> Result<Router, String> {
    let tasks = root.join("process/improvements");
    std::fs::create_dir_all(&tasks).map_err(|e| format!("{}: {e}", tasks.display()))?;
    crate::tls_ready();
    let http = reqwest::Client::builder()
        .no_proxy()
        .timeout(std::time::Duration::from_secs(30))
        .build()
        .map_err(|e| e.to_string())?;
    Ok(Router::new()
        .route("/api/process/logs/{id}/insights", get(list_insights))
        .route(
            "/api/process/logs/{id}/insights/{insight}/workflow",
            post(draft_workflow),
        )
        .route("/api/improvements", get(list).post(create))
        .route("/api/improvements/{id}", get(show))
        .route("/api/improvements/{id}/approve", post(approve))
        .route("/api/improvements/{id}/measure", post(measure_effect))
        .with_state(Arc::new(Loop {
            root,
            tasks,
            engine,
            software_factory,
            http,
        })))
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
    id.len() == 16 && id.bytes().all(|b| b.is_ascii_hexdigit())
}

fn portal_user(headers: &HeaderMap) -> Option<String> {
    let raw = headers.get("x-factory-user")?.to_str().ok()?;
    let user = percent_encoding::percent_decode_str(raw)
        .decode_utf8()
        .ok()?
        .trim()
        .to_owned();
    (!user.is_empty()).then_some(user)
}

/// Insights with recommendations for a log and an optional regulation, and
/// the number of cases.
#[allow(clippy::result_large_err)] // the error is the reply, returned at once
pub(crate) fn insights_for(
    root: &std::path::Path,
    log_id: &str,
    model_id: Option<&str>,
) -> Result<(Vec<(Insight, Recommendation)>, usize), Response> {
    let log = crate::process::read_log(root, log_id)
        .ok_or_else(|| detail(StatusCode::NOT_FOUND, "Журнал не найден"))?;
    let regulation = match model_id.filter(|m| !m.is_empty()) {
        None => None,
        Some(id) => {
            let xml = crate::process::read_model(root, id)
                .ok_or_else(|| detail(StatusCode::NOT_FOUND, "Модель не найдена"))?;
            Some(
                BpmnModel::from_xml(&xml)
                    .map_err(|e| detail(StatusCode::UNPROCESSABLE_ENTITY, &e))?,
            )
        }
    };
    let total = log.cases.len();
    let found = insights(&log, regulation.as_ref()).into_iter().map(|i| {
        let recommendation = recommend(&i, total);
        (i, recommendation)
    });
    Ok((found.collect(), total))
}

/// Every improvement task, newest first.
pub(crate) fn tasks_in(root: &std::path::Path) -> Vec<Improvement> {
    let dir = root.join("process/improvements");
    let mut tasks: Vec<Improvement> = std::fs::read_dir(&dir)
        .into_iter()
        .flatten()
        .filter_map(|e| e.ok())
        .filter(|e| {
            e.file_name()
                .to_string_lossy()
                .strip_suffix(".json")
                .is_some_and(valid_id)
        })
        .filter_map(|e| serde_json::from_slice(&std::fs::read(e.path()).ok()?).ok())
        .collect();
    tasks.sort_by(|a: &Improvement, b| b.created_at.cmp(&a.created_at).then(b.id.cmp(&a.id)));
    tasks
}

impl Loop {
    fn path(&self, id: &str) -> Option<PathBuf> {
        valid_id(id).then(|| self.tasks.join(format!("{id}.json")))
    }

    fn load(&self, id: &str) -> Option<Improvement> {
        serde_json::from_slice(&std::fs::read(self.path(id)?).ok()?).ok()
    }

    fn save(&self, task: &Improvement) -> Result<(), String> {
        let path = self.path(&task.id).ok_or("invalid id")?;
        let tmp = path.with_extension("tmp");
        std::fs::write(
            &tmp,
            serde_json::to_vec_pretty(task).map_err(|e| e.to_string())?,
        )
        .and_then(|_| std::fs::rename(&tmp, &path))
        .map_err(|e| format!("{}: {e}", path.display()))
    }

    #[allow(clippy::result_large_err)] // the error is the reply, returned at once
    fn insights(
        &self,
        log_id: &str,
        model_id: Option<&str>,
    ) -> Result<(Vec<(Insight, Recommendation)>, usize), Response> {
        insights_for(&self.root, log_id, model_id)
    }

    /// The task with the current status of the factory it went to.
    fn view(&self, task: &Improvement) -> Value {
        let mut value = serde_json::to_value(task).unwrap_or(Value::Null);
        if let Some(change) = &task.change_id {
            value["factory_status"] = json!(self.engine.status_of(change));
        }
        value
    }
}

async fn blocking(work: impl FnOnce() -> Response + Send + 'static) -> Response {
    tokio::task::spawn_blocking(work)
        .await
        .unwrap_or_else(|_| detail(StatusCode::INTERNAL_SERVER_ERROR, "Расчёт прерван"))
}

#[derive(Deserialize)]
struct InsightsQuery {
    model: Option<String>,
}

async fn list_insights(
    State(state): State<Arc<Loop>>,
    UrlPath(log): UrlPath<String>,
    Query(query): Query<InsightsQuery>,
) -> Response {
    blocking(move || match state.insights(&log, query.model.as_deref()) {
        Ok((found, _)) => {
            let list: Vec<Value> = found
                .into_iter()
                .map(|(insight, recommendation)| {
                    let mut value = serde_json::to_value(&insight).unwrap_or(Value::Null);
                    value["recommendation"] = json!(recommendation);
                    value
                })
                .collect();
            Json(list).into_response()
        }
        Err(response) => response,
    })
    .await
}

#[derive(Deserialize)]
struct Create {
    log: String,
    model: Option<String>,
    insight: String,
    /// The recommendation's draft as refined by the user.
    draft: Option<String>,
}

async fn create(
    State(state): State<Arc<Loop>>,
    headers: HeaderMap,
    Json(body): Json<Create>,
) -> Response {
    let created_by = portal_user(&headers);
    blocking(move || {
        // The insight is recomputed from the stored data, never taken from the client.
        let (found, _) = match state.insights(&body.log, body.model.as_deref()) {
            Ok(found) => found,
            Err(response) => return response,
        };
        let Some((insight, mut recommendation)) =
            found.into_iter().find(|(i, _)| i.id == body.insight)
        else {
            return detail(StatusCode::NOT_FOUND, "Находка не найдена в этих данных");
        };
        let mut draft_edited_by = None;
        if let Some(draft) = body
            .draft
            .as_deref()
            .map(str::trim)
            .filter(|d| !d.is_empty() && *d != recommendation.draft)
        {
            if draft.chars().count() > 4000 {
                return detail(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Черновик длиннее 4000 символов",
                );
            }
            recommendation.draft = draft.to_owned();
            draft_edited_by = created_by.clone().or_else(|| Some("не указан".into()));
        }
        let log = crate::process::read_log(&state.root, &body.log).expect("checked above");
        let baseline = measure(&log, &insight.metric);
        let id = match crate::new_id() {
            Ok(id) => id,
            Err(e) => return detail(StatusCode::INTERNAL_SERVER_ERROR, &e),
        };
        let task = Improvement {
            id,
            log: body.log,
            model: body.model.filter(|m| !m.is_empty()),
            insight: serde_json::to_value(&insight).unwrap_or(Value::Null),
            recommendation,
            metric: insight.metric.clone(),
            baseline: baseline.value,
            baseline_cases: baseline.cases,
            status: TaskStatus::Proposed,
            created_at: now(),
            created_by,
            approved_at: None,
            approved_by: None,
            change_id: None,
            software_task_id: None,
            effect: None,
            draft_edited_by,
            delivery: None,
        };
        match state.save(&task) {
            Ok(()) => (StatusCode::CREATED, Json(state.view(&task))).into_response(),
            Err(e) => detail(StatusCode::INTERNAL_SERVER_ERROR, &e),
        }
    })
    .await
}

async fn list(State(state): State<Arc<Loop>>) -> Response {
    blocking(move || {
        let tasks = tasks_in(&state.root);
        Json(tasks.iter().map(|t| state.view(t)).collect::<Vec<_>>()).into_response()
    })
    .await
}

async fn show(State(state): State<Arc<Loop>>, UrlPath(id): UrlPath<String>) -> Response {
    blocking(move || match state.load(&id) {
        Some(task) => Json(state.view(&task)).into_response(),
        None => detail(StatusCode::NOT_FOUND, "Задача не найдена"),
    })
    .await
}

/// Records the approver and sends the task where its recommendation says.
async fn approve(
    State(state): State<Arc<Loop>>,
    UrlPath(id): UrlPath<String>,
    headers: HeaderMap,
) -> Response {
    let _task = TASKS.lock().await;
    let Some(mut task) = state.load(&id) else {
        return detail(StatusCode::NOT_FOUND, "Задача не найдена");
    };
    if task.status != TaskStatus::Proposed {
        return detail(StatusCode::CONFLICT, "Задача уже утверждена");
    }
    task.approved_at = Some(now());
    task.approved_by = portal_user(&headers);
    match task.recommendation.factory.as_str() {
        "changes" => match state.engine.submit(&task.recommendation.draft) {
            Ok(change) => {
                task.change_id = Some(change);
                task.status = TaskStatus::InFactory;
            }
            Err(SubmitError::Invalid(e) | SubmitError::Internal(e)) => {
                return detail(StatusCode::BAD_GATEWAY, &format!("Фабрика изменений: {e}"));
            }
        },
        "software" => {
            let Some(base) = &state.software_factory else {
                return detail(
                    StatusCode::SERVICE_UNAVAILABLE,
                    "Фабрика приложений не подключена к движку",
                );
            };
            let title: String = task.recommendation.title.chars().take(160).collect();
            let draft = json!({
                "title": title,
                "prompt": task.recommendation.draft,
                "slug": format!("improve-{}", &task.id[..8]),
                "start": false,
            });
            let created = state
                .http
                .post(format!("{base}/api/tasks"))
                .json(&draft)
                .send()
                .await;
            let body: Value = match created {
                Ok(response) if response.status().is_success() => {
                    response.json().await.unwrap_or(Value::Null)
                }
                Ok(response) => {
                    return detail(
                        StatusCode::BAD_GATEWAY,
                        &format!("Фабрика приложений ответила {}", response.status()),
                    );
                }
                Err(e) => {
                    return detail(
                        StatusCode::BAD_GATEWAY,
                        &format!("Фабрика приложений недоступна: {e}"),
                    );
                }
            };
            task.software_task_id = body["id"].as_str().map(str::to_owned);
            task.status = TaskStatus::InFactory;
        }
        _ => task.status = TaskStatus::AwaitingOwner,
    }
    match state.save(&task) {
        Ok(()) => Json(state.view(&task)).into_response(),
        Err(e) => detail(StatusCode::INTERNAL_SERVER_ERROR, &e),
    }
}

#[derive(Deserialize)]
struct Measure {
    log: String,
}

async fn measure_effect(
    State(state): State<Arc<Loop>>,
    UrlPath(id): UrlPath<String>,
    Json(body): Json<Measure>,
) -> Response {
    let _task = TASKS.lock().await;
    blocking(move || {
        let Some(mut task) = state.load(&id) else {
            return detail(StatusCode::NOT_FOUND, "Задача не найдена");
        };
        let Some(log) = crate::process::read_log(&state.root, &body.log) else {
            return detail(StatusCode::NOT_FOUND, "Журнал не найден");
        };
        let after = measure(&log, &task.metric);
        task.effect = Some(Effect {
            log: body.log,
            before: task.baseline,
            after: after.value,
            delta: after.value - task.baseline,
            cases_before: task.baseline_cases,
            cases_after: after.cases,
            enough_data: task.baseline_cases >= MIN_CASES && after.cases >= MIN_CASES,
        });
        task.status = TaskStatus::Measured;
        match state.save(&task) {
            Ok(()) => Json(state.view(&task)).into_response(),
            Err(e) => detail(StatusCode::INTERNAL_SERVER_ERROR, &e),
        }
    })
    .await
}

/// A short stable id for a workflow drafted from an insight.
fn draft_id(insight: &str) -> String {
    let hash = insight.bytes().fold(0xcbf29ce484222325u64, |h, b| {
        (h ^ u64::from(b)).wrapping_mul(0x100000001b3)
    });
    format!("auto-{:08x}", hash as u32)
}

/// The workflow a recommendation becomes (the built-in catalog template for
/// the insight's kind, at its place) and one trigger input per case of the
/// log to try it on. `None` when a workflow is not the right mechanism.
fn workflow_for(
    insight: &Insight,
    log_id: &str,
    log: &process_mining::EventLog,
) -> Option<(workflow_engine::Workflow, Vec<(String, Value)>)> {
    let applied = crate::templates::for_insight(insight, log_id, log, draft_id(&insight.id))?;
    Some((applied.workflow, applied.inputs))
}

/// Draft a workflow from an insight and try it on the log's history.
async fn draft_workflow(
    State(state): State<Arc<Loop>>,
    UrlPath((log_id, insight_id)): UrlPath<(String, String)>,
    Query(query): Query<InsightsQuery>,
) -> Response {
    blocking(move || {
        let (found, _) = match state.insights(&log_id, query.model.as_deref()) {
            Ok(found) => found,
            Err(response) => return response,
        };
        let Some((insight, recommendation)) = found.into_iter().find(|(i, _)| i.id == insight_id)
        else {
            return detail(StatusCode::NOT_FOUND, "Находка не найдена в этих данных");
        };
        let log = crate::process::read_log(&state.root, &log_id).expect("checked above");
        let Some((workflow, inputs)) = workflow_for(&insight, &log_id, &log) else {
            return detail(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Для этой находки workflow не предлагается: нужен владелец регламента или данных",
            );
        };
        let catalog = workflow_engine::Catalog::default();
        if let Err(errors) = workflow_engine::validate(&workflow, &catalog) {
            return detail(StatusCode::INTERNAL_SERVER_ERROR, &errors.join("; "));
        }
        let simulation = workflow_engine::simulate(&workflow, &catalog, &inputs);
        Json(json!({
            "workflow": workflow,
            "simulation": simulation,
            "cases": inputs.len(),
            "potential_hours_per_week": insight.weekly_hours_lost,
            "insight": insight,
            "recommendation": recommendation,
        }))
        .into_response()
    })
    .await
}
