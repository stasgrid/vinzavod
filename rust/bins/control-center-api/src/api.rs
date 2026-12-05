//! REST API для контрольного центра винзавода

use axum::{
    extract::{Path, State},
    http::StatusCode,
    response::Json,
    routing::{get, post},
    Router,
};
use serde::{Deserialize, Serialize};
use std::sync::Arc;
use tokio::sync::RwLock;
use tracing::{info, warn};

#[derive(Clone)]
pub struct ApiState {
    pipelines: Arc<RwLock<Vec<PipelineState>>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PipelineState {
    pub task_id: String,
    pub title: String,
    pub phase: String,
    pub execution_mode: String,
    pub progress: u8,
    pub agents_online: u8,
    pub success: Option<bool>,
    pub error: Option<String>,
    pub logs: Vec<LogEntry>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LogEntry {
    pub timestamp: String,
    pub agent: String,
    pub message: String,
    pub level: String,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct CreateTaskRequest {
    pub title: String,
    pub description: String,
    pub requirements: String,
    pub execution_mode: String, // "monolithic" or "swarm"
    pub autopilot_level: String, // "full", "review_pause", "manual"
}

#[derive(Debug, Serialize, Deserialize)]
pub struct TaskResponse {
    pub task_id: String,
    pub status: String,
    pub message: String,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct SystemHealthResponse {
    pub codex_connected: bool,
    pub openhands_running: bool,
    pub kata_ready: bool,
    pub github_connected: bool,
    pub openchoreo_available: bool,
    pub postgres_connected: bool,
    pub all_systems_operational: bool,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct MetricsResponse {
    pub tasks_today: u32,
    pub tasks_active: u32,
    pub tasks_completed: u32,
    pub success_rate: f32,
    pub avg_completion_time_hours: f32,
    pub cpu_usage_percent: f32,
    pub memory_used_gb: f32,
    pub memory_total_gb: f32,
}

pub async fn create_api_router() -> Router {
    let state = ApiState {
        pipelines: Arc::new(RwLock::new(create_demo_pipelines())),
    };

    Router::new()
        .route("/api/health", get(health_check))
        .route("/api/system/health", get(system_health))
        .route("/api/system/metrics", get(system_metrics))
        .route("/api/tasks", post(create_task))
        .route("/api/tasks/:task_id", get(get_task_status))
        .route("/api/pipelines", get(list_pipelines))
        .route("/api/pipelines/:task_id/logs", get(get_pipeline_logs))
        .with_state(state)
        .layer(tower_http::cors::CorsLayer::permissive())
}

fn create_demo_pipelines() -> Vec<PipelineState> {
    vec![
        PipelineState {
            task_id: "task-001".to_string(),
            title: "Auth Service Refactor".to_string(),
            phase: "testing".to_string(),
            execution_mode: "swarm".to_string(),
            progress: 65,
            agents_online: 4,
            success: None,
            error: None,
            logs: vec![
                LogEntry {
                    timestamp: "10:35".to_string(),
                    agent: "KATA".to_string(),
                    message: "Tests passed: 24/24 successful".to_string(),
                    level: "success".to_string(),
                },
                LogEntry {
                    timestamp: "10:34".to_string(),
                    agent: "KATA".to_string(),
                    message: "Security checks completed".to_string(),
                    level: "success".to_string(),
                },
                LogEntry {
                    timestamp: "10:33".to_string(),
                    agent: "UI".to_string(),
                    message: "login.html created (89 lines)".to_string(),
                    level: "info".to_string(),
                },
            ],
        },
        PipelineState {
            task_id: "task-002".to_string(),
            title: "Payment Gateway".to_string(),
            phase: "pending".to_string(),
            execution_mode: "monolithic".to_string(),
            progress: 0,
            agents_online: 4,
            success: None,
            error: None,
            logs: vec![],
        },
    ]
}

async fn health_check() -> Json<serde_json::Value> {
    Json(serde_json::json!({
        "status": "ok",
        "service": "vinzavod-control-center",
        "version": "1.0.0"
    }))
}

async fn system_health() -> Json<SystemHealthResponse> {
    Json(SystemHealthResponse {
        codex_connected: true,
        openhands_running: true,
        kata_ready: true,
        github_connected: true,
        openchoreo_available: true,
        postgres_connected: true,
        all_systems_operational: true,
    })
}

async fn system_metrics() -> Json<MetricsResponse> {
    Json(MetricsResponse {
        tasks_today: 12,
        tasks_active: 3,
        tasks_completed: 9,
        success_rate: 92.0,
        avg_completion_time_hours: 4.2,
        cpu_usage_percent: 45.0,
        memory_used_gb: 2.1,
        memory_total_gb: 16.0,
    })
}

async fn create_task(
    State(state): State<ApiState>,
    Json(req): Json<CreateTaskRequest>,
) -> Result<Json<TaskResponse>, StatusCode> {
    info!("Creating new task: {}", req.title);

    let task_id = format!("task-{}", uuid::Uuid::new_v4().simple());

    // Создаем новый pipeline
    let pipeline = PipelineState {
        task_id: task_id.clone(),
        title: req.title.clone(),
        phase: "pending".to_string(),
        execution_mode: req.execution_mode.clone(),
        progress: 0,
        agents_online: 4,
        success: None,
        error: None,
        logs: vec![
            LogEntry {
                timestamp: chrono::Utc::now().format("%H:%M").to_string(),
                agent: "SYSTEM".to_string(),
                message: format!("Task created: {}", req.title),
                level: "info".to_string(),
            },
        ],
    };

    // Запускаем симуляцию пайплайна в фоне
    let pipelines = state.pipelines.clone();
    let task_id_clone = task_id.clone();
    tokio::spawn(async move {
        simulate_pipeline(pipelines, task_id_clone).await;
    });

    // Добавляем в список
    let mut pipelines = state.pipelines.write().await;
    pipelines.push(pipeline);

    Ok(Json(TaskResponse {
        task_id,
        status: "accepted".to_string(),
        message: "Task created and queued for execution".to_string(),
    }))
}

async fn simulate_pipeline(pipelines: Arc<RwLock<Vec<PipelineState>>>, task_id: String) {
    let phases = vec![
        ("pending", 0),
        ("generation", 25),
        ("testing", 50),
        ("review", 75),
        ("deployment", 90),
        ("done", 100),
    ];

    for (phase, progress) in phases {
        tokio::time::sleep(tokio::time::Duration::from_secs(5)).await;

        let mut pipes = pipelines.write().await;
        if let Some(pipeline) = pipes.iter_mut().find(|p| p.task_id == task_id) {
            pipeline.phase = phase.to_string();
            pipeline.progress = progress;

            let agent = match phase {
                "generation" => "ARCHITECT",
                "testing" => "KATA",
                "review" => "REVIEWER",
                "deployment" => "OPENCHOREO",
                _ => "SYSTEM",
            };

            pipeline.logs.push(LogEntry {
                timestamp: chrono::Utc::now().format("%H:%M").to_string(),
                agent: agent.to_string(),
                message: format!("Phase {} started", phase),
                level: "info".to_string(),
            });

            if phase == "done" {
                pipeline.success = Some(true);
            }
        }
    }
}

async fn get_task_status(
    State(state): State<ApiState>,
    Path(task_id): Path<String>,
) -> Result<Json<PipelineState>, StatusCode> {
    let pipelines = state.pipelines.read().await;

    if let Some(pipeline) = pipelines.iter().find(|p| p.task_id == task_id) {
        Ok(Json(pipeline.clone()))
    } else {
        Err(StatusCode::NOT_FOUND)
    }
}

async fn list_pipelines(
    State(state): State<ApiState>,
) -> Json<Vec<PipelineState>> {
    let pipelines = state.pipelines.read().await;
    Json(pipelines.clone())
}

async fn get_pipeline_logs(
    State(state): State<ApiState>,
    Path(task_id): Path<String>,
) -> Result<Json<Vec<LogEntry>>, StatusCode> {
    let pipelines = state.pipelines.read().await;

    if let Some(pipeline) = pipelines.iter().find(|p| p.task_id == task_id) {
        Ok(Json(pipeline.logs.clone()))
    } else {
        Err(StatusCode::NOT_FOUND)
    }
}
