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

use agent_runtime::{
    orchestrator::{
        ControlCenterOrchestrator, ExecutionMode, OrchestratorConfig, PipelinePhase,
        PipelineState,
    },
    AutopilotLevel, AutopilotTask,
};

#[derive(Clone)]
pub struct ApiState {
    orchestrator: Arc<RwLock<ControlCenterOrchestrator>>,
    pipelines: Arc<RwLock<Vec<PipelineState>>>,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct CreateTaskRequest {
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
pub struct PipelineStatusResponse {
    pub task_id: String,
    pub phase: String,
    pub execution_mode: String,
    pub progress: u8,
    pub agents_online: u8,
    pub success: Option<bool>,
    pub error: Option<String>,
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
    let orchestrator = ControlCenterOrchestrator::new(OrchestratorConfig {
        workspace_root: std::env::current_dir().unwrap(),
        execution_mode: ExecutionMode::Swarm,
        use_kata_testing: true,
        create_github_pr: true,
        deploy_to_openchoreo: true,
    });

    let state = ApiState {
        orchestrator: Arc::new(RwLock::new(orchestrator)),
        pipelines: Arc::new(RwLock::new(Vec::new())),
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
}

async fn health_check() -> Json<serde_json::Value> {
    Json(serde_json::json!({
        "status": "ok",
        "service": "vinzavod-control-center",
        "version": "1.0.0"
    }))
}

async fn system_health(State(_state): State<ApiState>) -> Json<SystemHealthResponse> {
    // В реальной реализации проверяем подключения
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

async fn system_metrics(State(_state): State<ApiState>) -> Json<MetricsResponse> {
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
    info!("Creating new task: {}", req.description);

    let task_id = format!("task-{}", uuid::Uuid::new_v4());

    let execution_mode = match req.execution_mode.as_str() {
        "swarm" => ExecutionMode::Swarm,
        _ => ExecutionMode::Monolithic,
    };

    let autopilot_level = match req.autopilot_level.as_str() {
        "full" => AutopilotLevel::Full,
        "review_pause" => AutopilotLevel::ReviewPause,
        _ => AutopilotLevel::Manual,
    };

    let task = AutopilotTask {
        task_id: task_id.clone(),
        description: req.description,
        requirements: req.requirements,
        target_repo: ".".to_string(),
        autopilot_level,
    };

    // Запускаем задачу в фоне
    let orchestrator = state.orchestrator.clone();
    let pipelines = state.pipelines.clone();

    tokio::spawn(async move {
        let mut orch = orchestrator.write().await;
        match orch.run_full_pipeline(&task, execution_mode).await {
            Ok(result) => {
                info!("Task {} completed: {:?}", task_id, result);
                let mut pipes = pipelines.write().await;
                if let Some(pipeline) = pipes.iter_mut().find(|p| p.task_id == task_id) {
                    pipeline.phase = PipelinePhase::Done;
                    pipeline.success = Some(result.success);
                }
            }
            Err(e) => {
                warn!("Task {} failed: {}", task_id, e);
                let mut pipes = pipelines.write().await;
                if let Some(pipeline) = pipes.iter_mut().find(|p| p.task_id == task_id) {
                    pipeline.error = Some(e.to_string());
                    pipeline.success = Some(false);
                }
            }
        }
    });

    // Добавляем в список пайплайнов
    let mut pipelines = state.pipelines.write().await;
    pipelines.push(PipelineState {
        task_id: task_id.clone(),
        phase: PipelinePhase::Pending,
        execution_mode,
        swarm_context: None,
        kata_results: None,
        github_pr_url: None,
        deployment_status: None,
        decisions: Vec::new(),
        success: None,
        error: None,
    });

    Ok(Json(TaskResponse {
        task_id,
        status: "accepted".to_string(),
        message: "Task created and queued for execution".to_string(),
    }))
}

async fn get_task_status(
    State(state): State<ApiState>,
    Path(task_id): Path<String>,
) -> Result<Json<PipelineStatusResponse>, StatusCode> {
    let pipelines = state.pipelines.read().await;

    if let Some(pipeline) = pipelines.iter().find(|p| p.task_id == task_id) {
        let phase_str = match pipeline.phase {
            PipelinePhase::Pending => "pending",
            PipelinePhase::Generation => "generation",
            PipelinePhase::KataTesting => "testing",
            PipelinePhase::GitHubPR => "review",
            PipelinePhase::Deployment => "deployment",
            PipelinePhase::Done => "done",
        };

        let progress = match pipeline.phase {
            PipelinePhase::Pending => 0,
            PipelinePhase::Generation => 25,
            PipelinePhase::KataTesting => 50,
            PipelinePhase::GitHubPR => 75,
            PipelinePhase::Deployment => 90,
            PipelinePhase::Done => 100,
        };

        Ok(Json(PipelineStatusResponse {
            task_id: pipeline.task_id.clone(),
            phase: phase_str.to_string(),
            execution_mode: match pipeline.execution_mode {
                ExecutionMode::Monolithic => "monolithic".to_string(),
                ExecutionMode::Swarm => "swarm".to_string(),
            },
            progress,
            agents_online: 4,
            success: pipeline.success,
            error: pipeline.error.clone(),
        }))
    } else {
        Err(StatusCode::NOT_FOUND)
    }
}

async fn list_pipelines(
    State(state): State<ApiState>,
) -> Json<Vec<PipelineStatusResponse>> {
    let pipelines = state.pipelines.read().await;

    let responses: Vec<PipelineStatusResponse> = pipelines
        .iter()
        .map(|p| {
            let phase_str = match p.phase {
                PipelinePhase::Pending => "pending",
                PipelinePhase::Generation => "generation",
                PipelinePhase::KataTesting => "testing",
                PipelinePhase::GitHubPR => "review",
                PipelinePhase::Deployment => "deployment",
                PipelinePhase::Done => "done",
            };

            let progress = match p.phase {
                PipelinePhase::Pending => 0,
                PipelinePhase::Generation => 25,
                PipelinePhase::KataTesting => 50,
                PipelinePhase::GitHubPR => 75,
                PipelinePhase::Deployment => 90,
                PipelinePhase::Done => 100,
            };

            PipelineStatusResponse {
                task_id: p.task_id.clone(),
                phase: phase_str.to_string(),
                execution_mode: match p.execution_mode {
                    ExecutionMode::Monolithic => "monolithic".to_string(),
                    ExecutionMode::Swarm => "swarm".to_string(),
                },
                progress,
                agents_online: 4,
                success: p.success,
                error: p.error.clone(),
            }
        })
        .collect();

    Json(responses)
}

#[derive(Debug, Serialize)]
struct LogEntry {
    timestamp: String,
    agent: String,
    message: String,
    level: String,
}

async fn get_pipeline_logs(
    State(_state): State<ApiState>,
    Path(_task_id): Path<String>,
) -> Json<Vec<LogEntry>> {
    // В реальной реализации берём из БД
    Json(vec![
        LogEntry {
            timestamp: chrono::Utc::now().format("%H:%M:%S").to_string(),
            agent: "SYSTEM".to_string(),
            message: "Task started".to_string(),
            level: "info".to_string(),
        },
    ])
}
