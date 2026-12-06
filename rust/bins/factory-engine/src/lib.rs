//! The Rust engine. Its first slice is the change factory API; the portal
//! routes /api/changes here and the rest of /api to the Python engine until
//! those endpoints are ported too.

#[cfg(feature = "prototype-autopilot")]
pub mod autopilot;
pub mod delivery;
pub mod demo;
pub mod egress;
pub mod improvements;
pub mod mcp;
pub mod mcp_server;
pub mod process;
pub mod process_map;
pub mod tasks;
pub mod templates;
pub mod workflows;

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use axum::extract::{Path as UrlPath, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use change_factory::{
    ChangePlan, ChangeRequest, EvalMismatch, Model, Outcome, Regulation, RegulationIssue, Rules,
    Ticket,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    Running,
    Ready,
    NeedsAgreement,
    Failed,
    /// The factory team merged the change into the rules.
    Approved,
}

/// One change request and, once the pipeline finishes, its outcome.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ChangeRecord {
    pub id: String,
    pub text: String,
    /// Unix seconds.
    pub created_at: u64,
    pub status: Status,
    pub outcome: Option<Value>,
    pub error: Option<String>,
    /// Unix seconds when the factory team approved it.
    #[serde(default)]
    pub approved_at: Option<u64>,
    /// The signed-in user who approved it, as named by the portal.
    #[serde(default)]
    pub approved_by: Option<String>,
    /// How the run went: duration and every model call, in order.
    #[serde(default)]
    pub run: Option<RunInfo>,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct RunInfo {
    pub duration_ms: u64,
    pub model_calls: Vec<ModelCall>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ModelCall {
    /// plan, review_regulations, label or revise.
    pub kind: String,
    pub ms: u64,
    pub ok: bool,
}

/// Wraps the model to record each call's kind, duration and result.
struct Recording<'a> {
    inner: &'a dyn Model,
    calls: std::sync::Mutex<Vec<ModelCall>>,
}

impl Recording<'_> {
    fn time<T>(&self, kind: &str, call: impl FnOnce() -> Result<T, String>) -> Result<T, String> {
        let started = std::time::Instant::now();
        let result = call();
        self.calls
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .push(ModelCall {
                kind: kind.into(),
                ms: started.elapsed().as_millis() as u64,
                ok: result.is_ok(),
            });
        result
    }
}

impl Model for Recording<'_> {
    fn plan(&self, request: &str, rules: &Rules) -> Result<ChangePlan, String> {
        self.time("plan", || self.inner.plan(request, rules))
    }
    fn review_regulations(
        &self,
        plan: &ChangePlan,
        regulations: &[Regulation],
    ) -> Result<Vec<RegulationIssue>, String> {
        self.time("review_regulations", || {
            self.inner.review_regulations(plan, regulations)
        })
    }
    fn label(&self, request: &str, tickets: &[Ticket]) -> Result<Vec<String>, String> {
        self.time("label", || self.inner.label(request, tickets))
    }
    fn revise(
        &self,
        request: &str,
        rules: &Rules,
        plan: &ChangePlan,
        mismatches: &[EvalMismatch],
    ) -> Result<ChangePlan, String> {
        self.time("revise", || {
            self.inner.revise(request, rules, plan, mismatches)
        })
    }
}

#[derive(Debug)]
pub enum SubmitError {
    Invalid(String),
    Internal(String),
}

pub struct Engine {
    records: PathBuf,
    workspace: PathBuf,
    model: Arc<dyn Model>,
    /// Each run makes several model calls; at most this many run at once.
    runs: Arc<tokio::sync::Semaphore>,
    /// Serializes merges into the rules repository.
    merging: std::sync::Mutex<()>,
}

const CONCURRENT_RUNS: usize = 2;

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

impl Engine {
    pub fn new(
        records: PathBuf,
        workspace: PathBuf,
        model: Arc<dyn Model>,
    ) -> Result<Arc<Self>, String> {
        std::fs::create_dir_all(&records).map_err(|e| format!("{}: {e}", records.display()))?;
        demo::load(&workspace)?; // fail at start, not on the first request
        let engine = Self {
            records,
            workspace,
            model,
            runs: Arc::new(tokio::sync::Semaphore::new(CONCURRENT_RUNS)),
            merging: std::sync::Mutex::new(()),
        };
        // A run in flight when the engine stopped will never finish.
        for mut record in engine
            .list()
            .into_iter()
            .filter(|r| r.status == Status::Running)
        {
            record.status = Status::Failed;
            record.error =
                Some("Движок перезапущен во время выполнения, отправьте запрос заново".into());
            engine.save(&record)?;
        }
        Ok(Arc::new(engine))
    }

    pub fn router(self: Arc<Self>) -> Router {
        Router::new()
            .route("/api/changes", get(list).post(submit))
            .route("/api/changes/{id}", get(show))
            .route("/api/changes/{id}/approve", post(approve))
            .route("/healthz", get(|| async { StatusCode::NO_CONTENT }))
            .route("/metrics", get(metrics))
            .route("/api/me", get(me))
            .layer(axum::middleware::from_fn(same_origin_mutations))
            .with_state(self)
    }

    fn path(&self, id: &str) -> Option<PathBuf> {
        let valid = id.len() == 16 && id.bytes().all(|b| b.is_ascii_hexdigit());
        valid.then(|| self.records.join(format!("{id}.json")))
    }

    /// Records a change request and runs the pipeline in the background
    /// (at most a few at once). Returns the request id.
    pub fn submit(self: &Arc<Self>, text: &str) -> Result<String, SubmitError> {
        let text = text.trim().to_owned();
        if text.is_empty() {
            return Err(SubmitError::Invalid(
                "Опишите, что нужно изменить в автоматизации".into(),
            ));
        }
        if text.chars().count() > 4000 {
            return Err(SubmitError::Invalid("Запрос длиннее 4000 символов".into()));
        }
        let record = ChangeRecord {
            id: new_id().map_err(SubmitError::Internal)?,
            text,
            created_at: now(),
            status: Status::Running,
            outcome: None,
            error: None,
            approved_at: None,
            approved_by: None,
            run: None,
        };
        self.save(&record).map_err(SubmitError::Internal)?;
        let id = record.id.clone();
        let runner = self.clone();
        tokio::spawn(async move {
            let Ok(permit) = runner.runs.clone().acquire_owned().await else {
                return;
            };
            let _ = tokio::task::spawn_blocking(move || {
                runner.execute(record);
                drop(permit);
            })
            .await;
        });
        Ok(id)
    }

    /// The current status of a change request, if it exists.
    pub fn status_of(&self, id: &str) -> Option<Status> {
        self.load(id).map(|record| record.status)
    }

    fn save(&self, record: &ChangeRecord) -> Result<(), String> {
        let path = self.path(&record.id).ok_or("invalid id")?;
        let tmp = path.with_extension("tmp");
        let json = serde_json::to_vec_pretty(record).map_err(|e| e.to_string())?;
        std::fs::write(&tmp, json)
            .and_then(|_| std::fs::rename(&tmp, &path))
            .map_err(|e| format!("{}: {e}", path.display()))
    }

    fn load(&self, id: &str) -> Option<ChangeRecord> {
        let text = std::fs::read(self.path(id)?).ok()?;
        serde_json::from_slice(&text).ok()
    }

    fn list(&self) -> Vec<ChangeRecord> {
        let mut records: Vec<ChangeRecord> = std::fs::read_dir(&self.records)
            .into_iter()
            .flatten()
            .filter_map(|entry| entry.ok())
            .filter_map(|entry| {
                let name = entry.file_name().to_string_lossy().into_owned();
                self.load(name.strip_suffix(".json")?)
            })
            .collect();
        records.sort_by(|a, b| b.created_at.cmp(&a.created_at).then(b.id.cmp(&a.id)));
        records
    }

    /// Runs the pipeline to completion and records the result.
    fn execute(&self, mut record: ChangeRecord) {
        let started = std::time::Instant::now();
        let recording = Recording {
            inner: self.model.as_ref(),
            calls: Default::default(),
        };
        let request = ChangeRequest {
            id: record.id.clone(),
            text: record.text.clone(),
        };
        let result = demo::load(&self.workspace)
            .and_then(|workspace| change_factory::run(&request, &workspace, &recording));
        match result {
            Ok(outcome) => {
                record.status = match outcome {
                    Outcome::Ready(_) => Status::Ready,
                    Outcome::NeedsAgreement { .. } => Status::NeedsAgreement,
                };
                record.outcome = serde_json::to_value(&outcome).ok();
            }
            Err(error) => {
                tracing::warn!("change {}: {error}", record.id);
                record.status = Status::Failed;
                record.error = Some(error);
            }
        }
        record.run = Some(RunInfo {
            duration_ms: started.elapsed().as_millis() as u64,
            model_calls: recording
                .calls
                .into_inner()
                .unwrap_or_else(std::sync::PoisonError::into_inner),
        });
        if let Err(e) = self.save(&record) {
            tracing::error!("change {}: {e}", record.id);
        }
    }
}

fn detail(status: StatusCode, message: &str) -> Response {
    (status, Json(json!({"detail": message}))).into_response()
}

pub(crate) fn new_id() -> Result<String, String> {
    let mut bytes = [0u8; 8];
    std::fs::File::open("/dev/urandom")
        .and_then(|mut f| std::io::Read::read_exact(&mut f, &mut bytes))
        .map_err(|e| format!("/dev/urandom: {e}"))?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}

#[derive(Deserialize)]
struct Submit {
    text: String,
}

async fn submit(State(engine): State<Arc<Engine>>, body: Option<Json<Submit>>) -> Response {
    let text = body.map(|Json(b)| b.text).unwrap_or_default();
    match engine.submit(&text) {
        Ok(id) => (
            StatusCode::ACCEPTED,
            Json(json!({"id": id, "status": Status::Running})),
        )
            .into_response(),
        Err(SubmitError::Invalid(message)) => detail(StatusCode::UNPROCESSABLE_ENTITY, &message),
        Err(SubmitError::Internal(message)) => detail(StatusCode::INTERNAL_SERVER_ERROR, &message),
    }
}

async fn show(State(engine): State<Arc<Engine>>, UrlPath(id): UrlPath<String>) -> Response {
    match engine.load(&id) {
        Some(record) => Json(record).into_response(),
        None => detail(StatusCode::NOT_FOUND, "Запрос на изменение не найден"),
    }
}

/// Summaries only: the full outcome is fetched per change.
async fn list(State(engine): State<Arc<Engine>>) -> Response {
    let items: Vec<Value> = engine
        .list()
        .into_iter()
        .map(
            |r| json!({"id": r.id, "text": r.text, "created_at": r.created_at, "status": r.status}),
        )
        .collect();
    Json(items).into_response()
}

/// The factory team's button: merge a ready change into the rules.
async fn approve(
    State(engine): State<Arc<Engine>>,
    UrlPath(id): UrlPath<String>,
    headers: axum::http::HeaderMap,
) -> Response {
    let approved_by = portal_user(&headers);
    let worker = engine.clone();
    let result = tokio::task::spawn_blocking(move || {
        let _merging = worker
            .merging
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        let Some(mut record) = worker.load(&id) else {
            return Err((
                StatusCode::NOT_FOUND,
                "Запрос на изменение не найден".to_owned(),
            ));
        };
        if record.status != Status::Ready {
            return Err((
                StatusCode::CONFLICT,
                "Принять можно только запрос со статусом «Готов PR»".to_owned(),
            ));
        }
        let branch = record
            .outcome
            .as_ref()
            .and_then(|o| o["branch"].as_str())
            .unwrap_or_default()
            .to_owned();
        change_factory::merge_change(&worker.workspace.join("rules-repo"), &branch)
            .map_err(|e| (StatusCode::CONFLICT, e))?;
        record.status = Status::Approved;
        record.approved_at = Some(now());
        record.approved_by = approved_by;
        worker
            .save(&record)
            .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e))?;
        Ok(record)
    })
    .await;
    match result {
        Ok(Ok(record)) => Json(record).into_response(),
        Ok(Err((status, message))) => detail(status, &message),
        Err(_) => detail(StatusCode::INTERNAL_SERVER_ERROR, "approve task failed"),
    }
}

/// The signed-in user named by the portal (percent-encoded UTF-8). The portal
/// drops any client-supplied value, and the engine listens on loopback only.
/// The stand of a model that is not connected (no Codex CLI in the
/// container): the engine still serves process mining, the map, workflows,
/// the catalog and MCP; the change factory and the designer explain why
/// they cannot answer.
pub struct Unavailable(pub String);

impl Unavailable {
    fn refuse<T>(&self) -> Result<T, String> {
        Err(format!("Модель не подключена: {}", self.0))
    }
}

impl change_factory::Model for Unavailable {
    fn plan(
        &self,
        _: &str,
        _: &change_factory::Rules,
    ) -> Result<change_factory::ChangePlan, String> {
        self.refuse()
    }
    fn review_regulations(
        &self,
        _: &change_factory::ChangePlan,
        _: &[change_factory::Regulation],
    ) -> Result<Vec<change_factory::RegulationIssue>, String> {
        self.refuse()
    }
    fn label(&self, _: &str, _: &[change_factory::Ticket]) -> Result<Vec<String>, String> {
        self.refuse()
    }
    fn revise(
        &self,
        _: &str,
        _: &change_factory::Rules,
        _: &change_factory::ChangePlan,
        _: &[change_factory::EvalMismatch],
    ) -> Result<change_factory::ChangePlan, String> {
        self.refuse()
    }
}

impl workflows::Designer for Unavailable {
    fn draft(&self, _: &str, _: Value) -> Result<Value, String> {
        self.refuse()
    }
}

/// reqwest uses rustls without a bundled crypto provider: ring is installed
/// once before any client is built.
pub(crate) fn tls_ready() {
    static ONCE: std::sync::Once = std::sync::Once::new();
    ONCE.call_once(|| {
        let _ = rustls::crypto::ring::default_provider().install_default();
    });
}

/// FACTORY_ADMINS: comma-separated e-mails (or names) of the center's
/// administrators. Unset means a stand without roles: everyone is one.
pub fn admins() -> Option<&'static [String]> {
    static ADMINS: std::sync::OnceLock<Option<Vec<String>>> = std::sync::OnceLock::new();
    ADMINS
        .get_or_init(|| {
            let list: Vec<String> = std::env::var("FACTORY_ADMINS")
                .unwrap_or_default()
                .split(',')
                .map(|a| a.trim().to_lowercase())
                .filter(|a| !a.is_empty())
                .collect();
            (!list.is_empty()).then_some(list)
        })
        .as_deref()
}

/// The e-mail of `Name <email>`, or the whole name, lower-cased.
fn identity(user: &str) -> String {
    match (user.rfind('<'), user.rfind('>')) {
        (Some(start), Some(end)) if start < end => user[start + 1..end].trim().to_lowercase(),
        _ => user.trim().to_lowercase(),
    }
}

/// Whether the portal's user may change what the center may call.
pub(crate) fn is_admin(headers: &axum::http::HeaderMap) -> bool {
    match admins() {
        None => true,
        Some(list) => portal_user(headers).is_some_and(|user| list.contains(&identity(&user))),
    }
}

pub(crate) fn forbidden() -> Response {
    detail(
        StatusCode::FORBIDDEN,
        "Это действие доступно администраторам центра",
    )
}

pub(crate) fn portal_user(headers: &axum::http::HeaderMap) -> Option<String> {
    let raw = headers.get("x-factory-user")?.to_str().ok()?;
    let user = percent_encoding::percent_decode_str(raw)
        .decode_utf8()
        .ok()?
        .trim()
        .to_owned();
    (!user.is_empty()).then_some(user)
}

/// Why the guard refuses a request, if it does.
fn refusal(request: &axum::extract::Request) -> Option<&'static str> {
    let header = |name: &str| {
        request
            .headers()
            .get(name)
            .and_then(|h| h.to_str().ok())
            .unwrap_or("")
            .to_owned()
    };
    // Browsers always send Host; a rebound page sends its own name.
    let host = header("host");
    if !host.is_empty() && !loopback_host(&host) {
        return Some("Unknown host");
    }
    let safe = matches!(request.method().as_str(), "GET" | "HEAD" | "OPTIONS");
    if safe || !request.headers().contains_key("origin") {
        return None;
    }
    let page = header("x-factory-host");
    let host = if page.is_empty() {
        header("host")
    } else {
        page
    };
    let origin = header("origin");
    let authority = origin
        .strip_prefix("https://")
        .or_else(|| origin.strip_prefix("http://"));
    (host.is_empty() || authority != Some(host.as_str())).then_some("Cross-origin mutation denied")
}

/// Every route of the engine behind the request guard.
pub fn protect(router: Router) -> Router {
    router.layer(axum::middleware::from_fn(same_origin_mutations))
}

/// 127.0.0.1, any 127/8 address, localhost or [::1], with or without a port.
fn loopback_host(authority: &str) -> bool {
    let host = match authority.rsplit_once(':') {
        Some((host, port))
            if !host.is_empty()
                && port.bytes().all(|b| b.is_ascii_digit())
                && !authority.ends_with(']') =>
        {
            host
        }
        _ => authority,
    };
    let host = host.trim_start_matches('[').trim_end_matches(']');
    host.eq_ignore_ascii_case("localhost")
        || host
            .parse::<std::net::IpAddr>()
            .is_ok_and(|ip| ip.is_loopback())
}

/// The engine listens on loopback and trusts the portal's user header there:
/// it answers only requests addressed to a loopback Host (a browser page
/// rebound to 127.0.0.1 sends its own name), and a browser mutation must
/// come from the page the portal served (`x-factory-host`, else Host) over
/// http or, behind a TLS ingress, https.
pub(crate) async fn same_origin_mutations(
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    if let Some(reason) = refusal(&request) {
        return (StatusCode::FORBIDDEN, reason).into_response();
    }
    next.run(request).await
}

/// Who the portal says the user is, and whether they administer the center.
async fn me(headers: axum::http::HeaderMap) -> Response {
    Json(json!({"user": portal_user(&headers), "admin": is_admin(&headers), "roles": admins().is_some()})).into_response()
}

/// Prometheus text format, derived from the stored records.
async fn metrics(State(engine): State<Arc<Engine>>) -> Response {
    let root = engine
        .records
        .parent()
        .map(Path::to_path_buf)
        .unwrap_or_default();
    let (records, center) =
        tokio::task::spawn_blocking(move || (engine.list(), center_metrics(&root)))
            .await
            .unwrap_or_default();
    let mut by_status = std::collections::BTreeMap::new();
    for status in ["running", "ready", "needs_agreement", "failed", "approved"] {
        by_status.insert(status.to_owned(), 0u64);
    }
    let mut calls = std::collections::BTreeMap::<String, (u64, u64)>::new();
    let (mut runs, mut run_ms) = (0u64, 0u64);
    for record in &records {
        let status = serde_json::to_value(record.status)
            .ok()
            .and_then(|v| v.as_str().map(str::to_owned))
            .unwrap_or_default();
        *by_status.entry(status).or_default() += 1;
        if let Some(run) = &record.run {
            runs += 1;
            run_ms += run.duration_ms;
            for call in &run.model_calls {
                let entry = calls.entry(call.kind.clone()).or_default();
                entry.0 += 1;
                entry.1 += u64::from(!call.ok);
            }
        }
    }
    let mut out = String::from(
        "# HELP factory_changes_total Change requests by current status.\n# TYPE factory_changes_total gauge\n",
    );
    for (status, count) in &by_status {
        out += &format!("factory_changes_total{{status=\"{status}\"}} {count}\n");
    }
    out += "# HELP factory_change_run_seconds Pipeline run duration.\n# TYPE factory_change_run_seconds summary\n";
    out += &format!(
        "factory_change_run_seconds_sum {:.3}\nfactory_change_run_seconds_count {runs}\n",
        run_ms as f64 / 1000.0
    );
    out += "# HELP factory_model_calls_total Model calls by kind.\n# TYPE factory_model_calls_total counter\n";
    for (kind, (count, _)) in &calls {
        out += &format!("factory_model_calls_total{{kind=\"{kind}\"}} {count}\n");
    }
    out += "# HELP factory_model_call_errors_total Failed model calls by kind.\n# TYPE factory_model_call_errors_total counter\n";
    for (kind, (_, errors)) in &calls {
        out += &format!("factory_model_call_errors_total{{kind=\"{kind}\"}} {errors}\n");
    }
    out += &center;
    out += &mcp_server::metrics();
    (
        [(
            axum::http::header::CONTENT_TYPE,
            "text/plain; version=0.0.4",
        )],
        out,
    )
        .into_response()
}

/// Workflows, executions, improvement tasks, catalog and MCP keys, from the
/// stored data.
fn center_metrics(root: &Path) -> String {
    let base = root.join("workflows");
    let workflows = workflows::workflows_in(&base.join("repo"));
    let anchored = workflows.iter().filter(|w| w.anchor.is_some()).count();
    let mut out = format!(
        "# HELP factory_workflows Saved workflows.\n# TYPE factory_workflows gauge\nfactory_workflows {}\n\
         # HELP factory_workflows_anchored Saved workflows anchored to a process map.\n# TYPE factory_workflows_anchored gauge\n\
         factory_workflows_anchored {anchored}\n",
        workflows.len()
    );
    let mut executions: std::collections::BTreeMap<String, u64> = [
        "running",
        "succeeded",
        "failed",
        "waiting_approval",
        "waiting_timer",
    ]
    .iter()
    .map(|s| (s.to_string(), 0))
    .collect();
    for execution in workflows::executions_in(&base.join("executions")) {
        let status = serde_json::to_value(execution.status)
            .ok()
            .and_then(|v| v.as_str().map(str::to_owned))
            .unwrap_or_default();
        *executions.entry(status).or_default() += 1;
    }
    out += "# HELP factory_workflow_executions Stored workflow executions by status.\n# TYPE factory_workflow_executions gauge\n";
    for (status, count) in &executions {
        out += &format!("factory_workflow_executions{{status=\"{status}\"}} {count}\n");
    }
    let mut tasks: std::collections::BTreeMap<String, u64> =
        ["proposed", "in_factory", "awaiting_owner", "measured"]
            .iter()
            .map(|s| (s.to_string(), 0))
            .collect();
    for task in improvements::tasks_in(root) {
        let status = serde_json::to_value(task.status)
            .ok()
            .and_then(|v| v.as_str().map(str::to_owned))
            .unwrap_or_default();
        *tasks.entry(status).or_default() += 1;
    }
    out += "# HELP factory_improvements Improvement tasks by status.\n# TYPE factory_improvements gauge\n";
    for (status, count) in &tasks {
        out += &format!("factory_improvements{{status=\"{status}\"}} {count}\n");
    }
    let (builtin, team) = templates::counts(root);
    out += &format!(
        "# HELP factory_templates Catalog templates by source.\n# TYPE factory_templates gauge\n\
         factory_templates{{source=\"builtin\"}} {builtin}\nfactory_templates{{source=\"team\"}} {team}\n"
    );
    let (read, write) = mcp_server::key_counts(root);
    out += &format!(
        "# HELP factory_mcp_keys MCP access keys by widest scope.\n# TYPE factory_mcp_keys gauge\n\
         factory_mcp_keys{{scope=\"read\"}} {read}\nfactory_mcp_keys{{scope=\"write\"}} {write}\n"
    );
    out
}
