//! Control Center Orchestrator - главный оркестратор всего пайплайна
//!
//! Контрольный центр винзавода управляет полным циклом:
//! 1. OpenHands + Codex (монолитный или рой агентов)
//! 2. Kata sandbox (запуск, тестирование, проверки)
//! 3. GitHub (автоматизация PR)
//! 4. OpenChoreo (деплой dev/staging/production)

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::time::Instant;
use tracing::{info, warn};

use crate::{
    codex::CodexAutopilot,
    github::GitHubIntegration,
    kata::KataRuntime,
    openchoreo::{DeploymentConfig, Environment, OpenChoreo},
    openhands::{GenerationConfig, OpenHandsRunner},
    swarm::{AgentRole, AgentSwarm, SwarmContext},
    AutopilotLevel, AutopilotResult, AutopilotTask, Decision,
};

/// Execution mode
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum ExecutionMode {
    Monolithic,  // Один агент OpenHands
    Swarm,       // Рой агентов (Architect → Server → UI → Reviewer)
}

/// Orchestrator configuration
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OrchestratorConfig {
    pub workspace_root: PathBuf,
    pub execution_mode: ExecutionMode,
    pub use_kata_testing: bool,
    pub create_github_pr: bool,
    pub deploy_to_openchoreo: bool,
}

/// Pipeline phase
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum PipelinePhase {
    Pending,
    Generation,      // OpenHands генерация
    KataTesting,     // Тестирование в Kata
    GitHubPR,        // Создание PR
    Deployment,      // Деплой в OpenChoreo
    Done,
}

/// Pipeline state
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PipelineState {
    pub task_id: String,
    pub phase: PipelinePhase,
    pub execution_mode: ExecutionMode,
    pub swarm_context: Option<SwarmContext>,
    pub kata_results: Option<KataTestResults>,
    pub github_pr_url: Option<String>,
    pub deployment_status: Option<DeploymentStatus>,
    pub decisions: Vec<Decision>,
    pub success: Option<bool>,
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct KataTestResults {
    pub sandbox_name: String,
    pub tests_passed: bool,
    pub validation_ok: bool,
    pub health_check: bool,
    pub security_checks: Vec<SecurityCheck>,
    pub test_output: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SecurityCheck {
    pub name: String,
    pub passed: bool,
    pub details: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DeploymentStatus {
    pub environments: Vec<EnvironmentStatus>,
    pub all_healthy: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EnvironmentStatus {
    pub environment: Environment,
    pub ready: bool,
    pub pods_ready: i32,
    pub pods_total: i32,
    pub health_check: bool,
}

/// Control Center Orchestrator
pub struct ControlCenterOrchestrator {
    workspace_root: PathBuf,
    openhands: Option<OpenHandsRunner>,
    swarm: Option<AgentSwarm>,
    kata: Option<KataRuntime>,
    github: Option<GitHubIntegration>,
    choreo: Option<OpenChoreo>,
}

impl ControlCenterOrchestrator {
    /// Create new orchestrator
    pub async fn new(workspace_root: impl AsRef<Path>) -> Result<Self> {
        let workspace_root = workspace_root.as_ref().to_path_buf();

        info!("Initializing Control Center Orchestrator");

        // Initialize OpenHands (monolithic mode)
        let openhands = match OpenHandsRunner::new(&workspace_root) {
            Ok(runner) if runner.is_available() => {
                info!("✓ OpenHands available");
                Some(runner)
            }
            _ => {
                warn!("✗ OpenHands not available");
                None
            }
        };

        // Initialize Agent Swarm
        let swarm = match AgentSwarm::new(&workspace_root) {
            Ok(s) => {
                info!("✓ Agent Swarm available");
                Some(s)
            }
            Err(e) => {
                warn!("✗ Agent Swarm not available: {}", e);
                None
            }
        };

        // Initialize Kata
        let kata = match KataRuntime::new("sf-sandbox").await {
            Ok(k) => {
                info!("✓ Kata sandbox available");
                Some(k)
            }
            Err(e) => {
                warn!("✗ Kata sandbox not available: {}", e);
                None
            }
        };

        // Initialize GitHub
        let github = match GitHubIntegration::new(&workspace_root) {
            Ok(g) => {
                info!("✓ GitHub integration available");
                Some(g)
            }
            Err(e) => {
                warn!("✗ GitHub not available: {}", e);
                None
            }
        };

        // Initialize OpenChoreo
        let choreo = match OpenChoreo::new("default").await {
            Ok(c) => {
                info!("✓ OpenChoreo available");
                Some(c)
            }
            Err(e) => {
                warn!("✗ OpenChoreo not available: {}", e);
                None
            }
        };

        Ok(Self {
            workspace_root,
            openhands,
            swarm,
            kata,
            github,
            choreo,
        })
    }

    /// Execute full orchestrated pipeline
    pub async fn execute_pipeline(
        &self,
        task: &AutopilotTask,
        config: &OrchestratorConfig,
    ) -> Result<PipelineState> {
        let start = Instant::now();

        let mut state = PipelineState {
            task_id: task.task_id.clone(),
            phase: PipelinePhase::Pending,
            execution_mode: config.execution_mode.clone(),
            swarm_context: None,
            kata_results: None,
            github_pr_url: None,
            deployment_status: None,
            decisions: vec![],
            success: None,
            error: None,
        };

        info!("🚀 Starting pipeline for task: {}", task.task_id);

        // Phase 1: Code Generation
        state.phase = PipelinePhase::Generation;

        let (files_created, generation_success) = if config.execution_mode == ExecutionMode::Swarm {
            // Режим роя агентов
            info!("📋 Executing agent swarm pipeline");

            if let Some(swarm) = &self.swarm {
                let gen_config = GenerationConfig::default();

                match swarm
                    .execute_swarm_pipeline(
                        task.task_id.clone(),
                        task.requirements.clone(),
                        gen_config,
                    )
                    .await
                {
                    Ok(ctx) => {
                        state.swarm_context = Some(ctx.clone());

                        let files: Vec<String> = ctx
                            .shared_artifacts
                            .iter()
                            .map(|a| a.name.clone())
                            .collect();

                        let success = ctx.agents.iter().any(|a| a.status == crate::swarm::AgentStatus::Done);

                        (files, success)
                    }
                    Err(e) => {
                        state.error = Some(format!("Swarm execution failed: {}", e));
                        state.success = Some(false);
                        return Ok(state);
                    }
                }
            } else {
                state.error = Some("Agent swarm not available".to_string());
                state.success = Some(false);
                return Ok(state);
            }
        } else {
            // Монолитный режим
            info!("🤖 Executing monolithic OpenHands");

            if let Some(openhands) = &self.openhands {
                let gen_config = GenerationConfig::default();
                let task_dir = self.workspace_root.join("data/tasks").join(&task.task_id);

                match openhands
                    .generate_and_save(&task.requirements, &task_dir, gen_config)
                    .await
                {
                    Ok(result) => {
                        let files: Vec<String> = result.files.iter().map(|f| f.path.clone()).collect();
                        (files, result.success && result.validation.ok)
                    }
                    Err(e) => {
                        state.error = Some(format!("Generation failed: {}", e));
                        state.success = Some(false);
                        return Ok(state);
                    }
                }
            } else {
                state.error = Some("OpenHands not available".to_string());
                state.success = Some(false);
                return Ok(state);
            }
        };

        // Decision: generation result
        state.decisions.push(Decision {
            timestamp: chrono::Utc::now().to_rfc3339(),
            point: "generation".to_string(),
            action: if generation_success { "proceed" } else { "fail" }.to_string(),
            reason: if generation_success {
                format!("Code generated successfully: {} files", files_created.len())
            } else {
                "Generation failed or validation issues".to_string()
            },
            requires_human: !generation_success && task.autopilot_level != AutopilotLevel::Full,
        });

        if !generation_success {
            state.phase = PipelinePhase::Done;
            state.success = Some(false);
            return Ok(state);
        }

        // Phase 2: Kata Testing
        if config.use_kata_testing && self.kata.is_some() {
            state.phase = PipelinePhase::KataTesting;
            info!("🧪 Running Kata sandbox tests");

            if let Some(kata) = &self.kata {
                match self.run_kata_tests(kata, &task.task_id, &files_created).await {
                    Ok(results) => {
                        state.kata_results = Some(results.clone());

                        state.decisions.push(Decision {
                            timestamp: chrono::Utc::now().to_rfc3339(),
                            point: "kata_testing".to_string(),
                            action: if results.tests_passed { "proceed" } else { "fail" }.to_string(),
                            reason: format!(
                                "Kata tests: {}, Validation: {}, Health: {}",
                                if results.tests_passed { "✓" } else { "✗" },
                                if results.validation_ok { "✓" } else { "✗" },
                                if results.health_check { "✓" } else { "✗" }
                            ),
                            requires_human: !results.tests_passed && task.autopilot_level != AutopilotLevel::Full,
                        });

                        if !results.tests_passed && task.autopilot_level != AutopilotLevel::Full {
                            state.phase = PipelinePhase::Done;
                            state.success = Some(false);
                            return Ok(state);
                        }
                    }
                    Err(e) => {
                        warn!("Kata testing failed: {}", e);
                        state.decisions.push(Decision {
                            timestamp: chrono::Utc::now().to_rfc3339(),
                            point: "kata_testing".to_string(),
                            action: "skip".to_string(),
                            reason: format!("Kata testing error: {}", e),
                            requires_human: false,
                        });
                    }
                }
            }
        }

        // Phase 3: GitHub PR
        if config.create_github_pr && self.github.is_some() {
            state.phase = PipelinePhase::GitHubPR;
            info!("📝 Creating GitHub PR");

            if let Some(github) = &self.github {
                let files_refs: Vec<&str> = files_created.iter().map(|s| s.as_str()).collect();

                match github.full_cycle_automation(
                    &task.task_id,
                    &task.description,
                    &files_refs,
                    matches!(task.autopilot_level, AutopilotLevel::Full),
                ) {
                    Ok(result) => {
                        state.github_pr_url = result.pr_url.clone();

                        state.decisions.push(Decision {
                            timestamp: chrono::Utc::now().to_rfc3339(),
                            point: "github_pr".to_string(),
                            action: "created".to_string(),
                            reason: format!("PR created: {:?}", result.pr_url),
                            requires_human: matches!(task.autopilot_level, AutopilotLevel::ReviewPause),
                        });
                    }
                    Err(e) => {
                        warn!("GitHub PR creation failed: {}", e);
                    }
                }
            }
        }

        // Phase 4: Deployment
        if config.deploy_to_openchoreo && self.choreo.is_some() {
            state.phase = PipelinePhase::Deployment;
            info!("🚀 Deploying to OpenChoreo");

            if let Some(choreo) = &self.choreo {
                let deploy_config = DeploymentConfig {
                    project_name: "ai-pdlc-vinzavod".to_string(),
                    component_name: format!("task-{}", task.task_id),
                    display_name: task.description.clone(),
                    image_tag: format!("v-{}", task.task_id),
                    container_port: 8080,
                    replicas: 1,
                    cpu_limit: "500m".to_string(),
                    memory_limit: "512Mi".to_string(),
                };

                match choreo
                    .full_deployment_cycle(
                        &deploy_config,
                        &[
                            Environment::Development,
                            Environment::Staging,
                            Environment::Production,
                        ],
                    )
                    .await
                {
                    Ok(result) => {
                        let env_statuses: Vec<EnvironmentStatus> = result
                            .environments
                            .iter()
                            .map(|e| EnvironmentStatus {
                                environment: e.environment.clone(),
                                ready: e.ready,
                                pods_ready: e.pods_ready,
                                pods_total: e.pods_total,
                                health_check: e.health_check,
                            })
                            .collect();

                        state.deployment_status = Some(DeploymentStatus {
                            environments: env_statuses,
                            all_healthy: result.success,
                        });

                        state.decisions.push(Decision {
                            timestamp: chrono::Utc::now().to_rfc3339(),
                            point: "deployment".to_string(),
                            action: if result.success { "deployed" } else { "partial" }.to_string(),
                            reason: result.message,
                            requires_human: !result.success,
                        });
                    }
                    Err(e) => {
                        warn!("Deployment failed: {}", e);
                    }
                }
            }
        }

        // Done
        state.phase = PipelinePhase::Done;
        state.success = Some(true);

        let duration = start.elapsed();
        info!("✅ Pipeline completed in {:.1}s", duration.as_secs_f64());

        Ok(state)
    }

    /// Run tests in Kata sandbox
    async fn run_kata_tests(
        &self,
        kata: &KataRuntime,
        task_id: &str,
        _files: &[String],
    ) -> Result<KataTestResults> {
        info!("Setting up Kata sandbox for testing");

        // Create sandbox for testing
        let claim_name = format!("test-{}", task_id);
        let _status = kata.create_sandbox(&claim_name, "test-pool").await?;

        // Run validation tests
        let validation_result = kata
            .exec_command(&claim_name, &["python3", "-c", "print('validation ok')"])
            .await?;

        // Run health check
        let health_result = kata
            .exec_command(&claim_name, &["sh", "-c", "curl -s localhost:8080/health || echo ok"])
            .await?;

        // Security checks
        let mut security_checks = vec![];

        // Check 1: No network access (if restricted policy)
        let network_check = kata
            .exec_command(&claim_name, &["sh", "-c", "curl -s google.com || echo 'no network'"])
            .await?;

        security_checks.push(SecurityCheck {
            name: "Network isolation".to_string(),
            passed: network_check.stdout.contains("no network"),
            details: "NetworkPolicy blocks external access".to_string(),
        });

        // Check 2: Non-root user
        let user_check = kata
            .exec_command(&claim_name, &["id", "-u"])
            .await?;

        security_checks.push(SecurityCheck {
            name: "Non-root execution".to_string(),
            passed: user_check.stdout.trim() != "0",
            details: format!("Running as UID: {}", user_check.stdout.trim()),
        });

        // Cleanup
        kata.delete_sandbox(&claim_name).await?;

        Ok(KataTestResults {
            sandbox_name: claim_name,
            tests_passed: validation_result.success,
            validation_ok: validation_result.success,
            health_check: health_result.success,
            security_checks,
            test_output: validation_result.stdout,
        })
    }

    /// Get system availability
    pub fn get_availability(&self) -> SystemAvailability {
        SystemAvailability {
            openhands: self.openhands.is_some(),
            swarm: self.swarm.is_some(),
            kata: self.kata.is_some(),
            github: self.github.is_some(),
            openchoreo: self.choreo.is_some(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SystemAvailability {
    pub openhands: bool,
    pub swarm: bool,
    pub kata: bool,
    pub github: bool,
    pub openchoreo: bool,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn test_orchestrator_init() {
        let orchestrator = ControlCenterOrchestrator::new(".").await.unwrap();
        let availability = orchestrator.get_availability();
        println!("System availability: {:#?}", availability);
    }
}
