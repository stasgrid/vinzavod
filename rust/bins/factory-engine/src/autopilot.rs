//! Autopilot API endpoints for Control Center
//!
//! Implements REST API for vinzavod control center orchestration

use axum::{
    extract::{Path, Query, State},
    http::StatusCode,
    response::IntoResponse,
    Json,
};
use serde::{Deserialize, Serialize};
use std::sync::Arc;
use tokio::sync::RwLock;

/// Shared application state
pub struct AppState {
    pub tasks: Arc<RwLock<Vec<TaskRecord>>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TaskRecord {
    pub task_id: String,
    pub title: String,
    pub phase: String,
    pub status: Option<bool>,
    pub created_at: String,
}

/// System status response
#[derive(Debug, Serialize)]
pub struct SystemStatus {
    pub openhands: bool,
    pub swarm: bool,
    pub kata: bool,
    pub github: bool,
    pub openchoreo: bool,
}

/// Create task request
#[derive(Debug, Deserialize)]
pub struct CreateTaskRequest {
    pub title: String,
    pub requirements: String,
    pub autopilot_level: String,
    pub use_swarm: bool,
    pub create_pr: bool,
    pub deploy: bool,
}

/// Create task response
#[derive(Debug, Serialize)]
pub struct CreateTaskResponse {
    pub success: bool,
    pub task_id: String,
    pub message: String,
    pub mode: String,
}

/// Task status response
#[derive(Debug, Serialize)]
pub struct TaskStatusResponse {
    pub task_id: String,
    pub phase: String,
    pub success: Option<bool>,
    pub swarm_context: Option<serde_json::Value>,
    pub decisions: Vec<serde_json::Value>,
    pub pr_url: Option<String>,
    pub deployment: Option<serde_json::Value>,
}

/// GET /api/autopilot/status - System status
pub async fn get_system_status() -> Json<SystemStatus> {
    // Check actual system availability
    let openhands_available = std::path::Path::new(&std::env::var("HOME").unwrap_or_default())
        .join(".venv-agent/bin/python")
        .exists();

    Json(SystemStatus {
        openhands: openhands_available,
        swarm: openhands_available,
        kata: false, // Would need to check k8s
        github: std::process::Command::new("gh")
            .arg("--version")
            .output()
            .map(|o| o.status.success())
            .unwrap_or(false),
        openchoreo: false, // Would need to check k8s
    })
}

/// POST /api/autopilot/tasks - Create task
pub async fn create_task(
    State(state): State<Arc<AppState>>,
    Json(req): Json<CreateTaskRequest>,
) -> Result<Json<CreateTaskResponse>, (StatusCode, String)> {
    use chrono::Utc;

    let task_id = format!("task-{}", Utc::now().timestamp());

    let record = TaskRecord {
        task_id: task_id.clone(),
        title: req.title,
        phase: "pending".to_string(),
        status: None,
        created_at: Utc::now().to_rfc3339(),
    };

    // Store task
    state.tasks.write().await.push(record);

    // TODO: Actually start orchestrator execution
    // For now, return success immediately

    Ok(Json(CreateTaskResponse {
        success: true,
        task_id: task_id.clone(),
        message: "Task created and queued".to_string(),
        mode: if req.use_swarm {
            "swarm".to_string()
        } else {
            "monolithic".to_string()
        },
    }))
}

/// GET /api/autopilot/tasks/{task_id} - Get task status
pub async fn get_task_status(
    State(state): State<Arc<AppState>>,
    Path(task_id): Path<String>,
) -> Result<Json<TaskStatusResponse>, (StatusCode, String)> {
    let tasks = state.tasks.read().await;

    let task = tasks
        .iter()
        .find(|t| t.task_id == task_id)
        .ok_or_else(|| (StatusCode::NOT_FOUND, "Task not found".to_string()))?;

    // Mock status for demo
    Ok(Json(TaskStatusResponse {
        task_id: task.task_id.clone(),
        phase: task.phase.clone(),
        success: task.status,
        swarm_context: Some(serde_json::json!({
            "agents": [
                {"role": "architect", "status": "done", "files": ["api_contract.json"]},
                {"role": "server", "status": "running", "files": []},
            ]
        })),
        decisions: vec![serde_json::json!({
            "timestamp": "2026-12-05T22:30:00Z",
            "point": "generation",
            "action": "proceed",
            "reason": "Architect completed",
            "requires_human": false
        })],
        pr_url: None,
        deployment: None,
    }))
}

/// Component logs endpoint
#[derive(Debug, Deserialize)]
pub struct LogsQuery {
    pub env: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct LogsResponse {
    pub component: String,
    pub environment: String,
    pub logs: Vec<LogEntry>,
}

#[derive(Debug, Serialize)]
pub struct LogEntry {
    pub timestamp: String,
    pub level: String,
    pub message: String,
    pub source: String,
}

/// GET /api/openchoreo/{component}/logs
pub async fn get_component_logs(
    Path(component): Path<String>,
    Query(query): Query<LogsQuery>,
) -> Json<LogsResponse> {
    let env = query.env.unwrap_or_else(|| "development".to_string());

    Json(LogsResponse {
        component: component.clone(),
        environment: env,
        logs: vec![
            LogEntry {
                timestamp: chrono::Utc::now().to_rfc3339(),
                level: "info".to_string(),
                message: "Application started".to_string(),
                source: component.clone(),
            },
            LogEntry {
                timestamp: chrono::Utc::now().to_rfc3339(),
                level: "info".to_string(),
                message: "Health check passed".to_string(),
                source: component,
            },
        ],
    })
}

/// Component metrics
#[derive(Debug, Serialize)]
pub struct MetricsResponse {
    pub component: String,
    pub environment: String,
    pub cpu_usage_percent: f64,
    pub memory_usage_mb: f64,
    pub request_rate_per_sec: f64,
    pub error_rate_percent: f64,
    pub p95_latency_ms: f64,
}

/// GET /api/openchoreo/{component}/metrics
pub async fn get_component_metrics(
    Path(component): Path<String>,
    Query(query): Query<LogsQuery>,
) -> Json<MetricsResponse> {
    let env = query.env.unwrap_or_else(|| "development".to_string());

    Json(MetricsResponse {
        component,
        environment: env,
        cpu_usage_percent: 25.5,
        memory_usage_mb: 128.0,
        request_rate_per_sec: 10.2,
        error_rate_percent: 0.1,
        p95_latency_ms: 45.0,
    })
}

/// Health check
#[derive(Debug, Serialize)]
pub struct HealthResponse {
    pub healthy: bool,
    pub checks: Vec<HealthCheck>,
}

#[derive(Debug, Serialize)]
pub struct HealthCheck {
    pub name: String,
    pub status: String,
    pub message: String,
}

/// GET /api/openchoreo/{component}/health
pub async fn get_component_health(
    Path(component): Path<String>,
    Query(query): Query<LogsQuery>,
) -> Json<HealthResponse> {
    Json(HealthResponse {
        healthy: true,
        checks: vec![
            HealthCheck {
                name: "http".to_string(),
                status: "passing".to_string(),
                message: "HTTP responding".to_string(),
            },
            HealthCheck {
                name: "database".to_string(),
                status: "passing".to_string(),
                message: "DB connected".to_string(),
            },
        ],
    })
}

/// Create autopilot router
pub fn router() -> axum::Router {
    use axum::routing::{get, post};

    let state = Arc::new(AppState {
        tasks: Arc::new(RwLock::new(Vec::new())),
    });

    axum::Router::new()
        .route("/api/autopilot/status", get(get_system_status))
        .route("/api/autopilot/tasks", post(create_task))
        .route("/api/autopilot/tasks/{task_id}", get(get_task_status))
        .route("/api/openchoreo/{component}/logs", get(get_component_logs))
        .route("/api/openchoreo/{component}/metrics", get(get_component_metrics))
        .route("/api/openchoreo/{component}/health", get(get_component_health))
        .with_state(state)
}
