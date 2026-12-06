//! Delivering an improvement to the team that owns it. The center does not
//! change a team's system by itself: it hands over a brief with the evidence
//! (an issue in the team's tracker, through the team's MCP tool), once per
//! task. Agent-prepared draft merge requests are opt-in per team
//! (`agent_mr`) and come with the agent sandbox.

use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use axum::extract::{Path as UrlPath, State};
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::egress::Egress;
use crate::improvements::{Delivery, Improvement, load_task, save_task};
use crate::mcp::McpClient;

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Tracker {
    /// A registered MCP server and its allowed tool that creates an issue.
    pub server: String,
    pub tool: String,
    /// Tool arguments; `{{ brief.title }}`, `{{ brief.markdown }}`,
    /// `{{ brief.team }}`, `{{ brief.repository }}` are filled in.
    #[serde(default)]
    pub arguments: Value,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Team {
    #[serde(default)]
    pub repository: Option<String>,
    #[serde(default)]
    pub tracker: Option<Tracker>,
    /// The team accepts draft merge requests prepared by the center's agent.
    #[serde(default)]
    pub agent_mr: bool,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Ownership {
    #[serde(default)]
    pub teams: BTreeMap<String, Team>,
}

struct Desk {
    root: PathBuf,
    egress: Egress,
}

pub fn router(root: PathBuf, egress: Egress) -> Router {
    Router::new()
        .route("/api/ownership", get(show_ownership).put(save_ownership))
        .route("/api/improvements/{id}/brief", get(show_brief))
        .route("/api/improvements/{id}/deliver", post(deliver))
        .with_state(Arc::new(Desk { root, egress }))
}

fn detail(status: StatusCode, message: &str) -> Response {
    (status, Json(json!({"detail": message}))).into_response()
}

pub fn ownership(root: &std::path::Path) -> Ownership {
    std::fs::read(root.join("ownership.json"))
        .ok()
        .and_then(|b| serde_json::from_slice(&b).ok())
        .unwrap_or_default()
}

async fn show_ownership(State(desk): State<Arc<Desk>>) -> Response {
    Json(ownership(&desk.root)).into_response()
}

async fn save_ownership(
    State(desk): State<Arc<Desk>>,
    headers: HeaderMap,
    Json(body): Json<Ownership>,
) -> Response {
    if !crate::is_admin(&headers) {
        return crate::forbidden();
    }
    let path = desk.root.join("ownership.json");
    let tmp = path.with_extension("tmp");
    let saved = serde_json::to_vec_pretty(&body)
        .map_err(|e| e.to_string())
        .and_then(|bytes| {
            std::fs::write(&tmp, bytes)
                .and_then(|_| std::fs::rename(&tmp, &path))
                .map_err(|e| e.to_string())
        });
    match saved {
        Ok(()) => Json(body).into_response(),
        Err(e) => detail(StatusCode::INTERNAL_SERVER_ERROR, &e),
    }
}

fn capitalized(text: &str) -> String {
    let mut chars = text.chars();
    chars
        .next()
        .map(|first| first.to_uppercase().chain(chars).collect())
        .unwrap_or_default()
}

/// The brief for the owning team: what is wrong, the evidence, what to do,
/// how the center will know it worked.
pub fn brief(task: &Improvement, root: &std::path::Path) -> Value {
    let insight = &task.insight;
    let team = insight["owner"].as_str().unwrap_or("").to_owned();
    let owners = ownership(root);
    let entry = owners.teams.get(&team);
    let title = format!("[ЦКП] {}", task.recommendation.title);
    let examples: Vec<&str> = insight["example_cases"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .collect();
    let hours = insight["weekly_hours_lost"].as_f64().unwrap_or(0.0);
    let map = match &task.model {
        Some(model) => format!("/map?log={}&model={}", task.log, model),
        None => format!("/map?log={}", task.log),
    };
    let mut markdown = format!(
        "## Что не так\n\n{}\n\n- Затронуто кейсов: {}\n",
        insight["title"].as_str().unwrap_or(""),
        insight["affected_cases"].as_u64().unwrap_or(0)
    );
    if !examples.is_empty() {
        markdown += &format!("- Примеры кейсов: {}\n", examples.join(", "));
    }
    if hours > 0.0 {
        markdown += &format!(
            "- Потери: ≈ {} ч в неделю\n",
            format!("{hours:.1}").replace('.', ",")
        );
    }
    markdown += &format!(
        "- Метрика: {} — сейчас {} (по {} кейсам)\n\n## Рекомендация\n\n{}\n\n## Критерий приёмки\n\n{} достигает {} \
         (сейчас {}). Центр измерит эффект на свежем журнале событий после изменения.\n\n## Контекст\n\n\
         - Журнал процесса: {}{}\n- Живая карта процесса: {map}\n- Задача центра: {}{}{}\n",
        task.metric.describe(),
        task.metric.show(task.baseline),
        task.baseline_cases,
        task.recommendation.draft,
        capitalized(&task.metric.describe()),
        task.metric.show(task.recommendation.target),
        task.metric.show(task.baseline),
        task.log,
        task.model
            .as_ref()
            .map(|m| format!(", регламент: {m}"))
            .unwrap_or_default(),
        task.id,
        task.created_by
            .as_ref()
            .map(|u| format!(", поставил(а) {u}"))
            .unwrap_or_default(),
        task.approved_by
            .as_ref()
            .map(|u| format!(", утвердил(а) {u}"))
            .unwrap_or_default(),
    );
    json!({
        "title": title,
        "markdown": markdown,
        "team": team,
        "repository": entry.and_then(|t| t.repository.clone()),
        "tracker": entry.and_then(|t| t.tracker.as_ref()).map(|t| format!("{}/{}", t.server, t.tool)),
        "agent_mr": entry.is_some_and(|t| t.agent_mr),
        "delivery": task.delivery,
    })
}

async fn show_brief(State(desk): State<Arc<Desk>>, UrlPath(id): UrlPath<String>) -> Response {
    let root = desk.root.clone();
    tokio::task::spawn_blocking(move || match load_task(&root, &id) {
        Some(task) => Json(brief(&task, &root)).into_response(),
        None => detail(StatusCode::NOT_FOUND, "Задача не найдена"),
    })
    .await
    .unwrap_or_else(|_| detail(StatusCode::INTERNAL_SERVER_ERROR, "Расчёт прерван"))
}

/// Creates the issue in the owning team's tracker, once per task.
async fn deliver(
    State(desk): State<Arc<Desk>>,
    UrlPath(id): UrlPath<String>,
    headers: HeaderMap,
) -> Response {
    let by = crate::portal_user(&headers);
    let now = || {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs()
    };
    // Claim the task: approved, not yet sent, marked as being sent on disk.
    let guard = crate::improvements::TASKS.lock().await;
    let Some(mut task) = load_task(&desk.root, &id) else {
        return detail(StatusCode::NOT_FOUND, "Задача не найдена");
    };
    if task.approved_by.is_none() {
        return detail(
            StatusCode::CONFLICT,
            "Сначала утвердите задачу: бриф уходит команде только после утверждения",
        );
    }
    if let Some(done) = &task.delivery {
        let detail = if done.pending {
            "Бриф передаётся команде прямо сейчас"
        } else {
            "Бриф уже передан команде"
        };
        return (
            StatusCode::CONFLICT,
            Json(json!({"detail": detail, "delivery": done})),
        )
            .into_response();
    }
    let brief = brief(&task, &desk.root);
    let team = brief["team"].as_str().unwrap_or("").to_owned();
    let owners = ownership(&desk.root);
    let Some(tracker) = owners.teams.get(&team).and_then(|t| t.tracker.clone()) else {
        return detail(
            StatusCode::UNPROCESSABLE_ENTITY,
            &format!(
                "У команды «{team}» в карте владения нет трекера: передайте бриф вручную или добавьте трекер"
            ),
        );
    };
    let (url, token, _) = match crate::workflows::tool_target(
        &desk.root.join("workflows"),
        &tracker.server,
        &tracker.tool,
    ) {
        Ok(target) => target,
        Err(e) => return detail(StatusCode::UNPROCESSABLE_ENTITY, &e),
    };
    task.delivery = Some(Delivery {
        channel: "tracker".into(),
        team: team.clone(),
        issue: Value::Null,
        at: now(),
        by: by.clone(),
        pending: true,
    });
    if let Err(e) = save_task(&desk.root, &task) {
        return detail(StatusCode::INTERNAL_SERVER_ERROR, &e);
    }
    drop(guard);
    let arguments = workflow_engine::render(&tracker.arguments, &json!({"brief": brief}));
    let sent = McpClient::new(desk.egress)
        .call_tool(&url, token, &tracker.tool, arguments)
        .await;
    // Record the outcome on the current task (others may have changed it meanwhile).
    let _task = crate::improvements::TASKS.lock().await;
    let Some(mut task) = load_task(&desk.root, &id) else {
        return detail(StatusCode::NOT_FOUND, "Задача не найдена");
    };
    let (status, reply) = match sent {
        Ok(issue) => {
            task.delivery = Some(Delivery {
                channel: "tracker".into(),
                team,
                issue,
                at: now(),
                by,
                pending: false,
            });
            (StatusCode::CREATED, None)
        }
        Err(e) => {
            task.delivery = None;
            (
                StatusCode::BAD_GATEWAY,
                Some(format!("Трекер команды «{team}»: {e}")),
            )
        }
    };
    if let Err(e) = save_task(&desk.root, &task) {
        return detail(StatusCode::INTERNAL_SERVER_ERROR, &e);
    }
    match reply {
        None => (status, Json(&task)).into_response(),
        Some(message) => detail(status, &message),
    }
}
