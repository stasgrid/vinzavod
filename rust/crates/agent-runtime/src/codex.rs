//! Codex autopilot orchestrator for full cycle automation

use crate::{
    github::GitHubIntegration,
    kata::KataRuntime,
    openchoreo::{DeploymentConfig, Environment, OpenChoreo},
    openhands::{GenerationConfig, OpenHandsRunner},
    AutopilotLevel, AutopilotResult, AutopilotTask, Decision,
};
use anyhow::{Context, Result};
use std::path::{Path, PathBuf};
use std::time::Instant;
use tracing::{info, warn};

/// Codex autopilot orchestrator
pub struct CodexAutopilot {
    workspace_root: PathBuf,
    openhands: Option<OpenHandsRunner>,
    github: Option<GitHubIntegration>,
    kata: Option<KataRuntime>,
    choreo: Option<OpenChoreo>,
}

impl CodexAutopilot {
    /// Create new autopilot orchestrator
    pub async fn new(workspace_root: impl AsRef<Path>) -> Result<Self> {
        let workspace_root = workspace_root.as_ref().to_path_buf();

        // Initialize OpenHands if available
        let openhands = match OpenHandsRunner::new(&workspace_root) {
            Ok(runner) if runner.is_available() => Some(runner),
            _ => {
                warn!("OpenHands not available");
                None
            }
        };

        // Initialize GitHub if available
        let github = match GitHubIntegration::new(&workspace_root) {
            Ok(gh) => Some(gh),
            Err(e) => {
                warn!("GitHub integration not available: {}", e);
                None
            }
        };

        // Initialize Kata runtime if available
        let kata = match KataRuntime::new("sf-sandbox").await {
            Ok(runtime) => Some(runtime),
            Err(e) => {
                warn!("Kata runtime not available: {}", e);
                None
            }
        };

        // Initialize OpenChoreo if available
        let choreo = match OpenChoreo::new("default").await {
            Ok(c) => Some(c),
            Err(e) => {
                warn!("OpenChoreo not available: {}", e);
                None
            }
        };

        Ok(Self {
            workspace_root,
            openhands,
            github,
            kata,
            choreo,
        })
    }

    /// Execute full autopilot cycle
    pub async fn execute_full_cycle(
        &self,
        task: &AutopilotTask,
        create_pr: bool,
        deploy: bool,
    ) -> Result<AutopilotResult> {
        let start = Instant::now();
        let mut decisions = Vec::new();

        info!("Starting autopilot cycle for task: {}", task.task_id);

        // Step 1: Code generation with OpenHands + Codex
        let generation_result = if let Some(openhands) = &self.openhands {
            let config = GenerationConfig {
                model: "gpt-5.6-sol".to_string(),
                backend: "codex".to_string(),
                timeout_secs: 600,
                max_iterations: 8,
            };

            let task_dir = self.workspace_root.join("data/autopilot").join(&task.task_id);
            tokio::fs::create_dir_all(&task_dir).await?;

            openhands
                .generate_and_save(&task.requirements, &task_dir, config)
                .await?
        } else {
            anyhow::bail!("OpenHands not available");
        };

        if !generation_result.success {
            return Ok(AutopilotResult {
                success: false,
                task_id: task.task_id.clone(),
                files_created: vec![],
                validation_passed: false,
                pr_created: false,
                pr_url: None,
                execution_time_secs: start.elapsed().as_secs_f64(),
                decisions,
                error: generation_result.error,
            });
        }

        let files_created: Vec<String> = generation_result
            .files
            .iter()
            .map(|f| f.path.clone())
            .collect();

        // Decision: validation passed
        let validation_decision = self.make_decision(
            if generation_result.validation.ok {
                "validation_passed"
            } else {
                "validation_failed"
            },
            &task.autopilot_level,
        );
        decisions.push(validation_decision);

        // Step 2: Create GitHub PR if requested
        let mut pr_url = None;
        let pr_created = if create_pr && self.github.is_some() {
            let pr_decision = self.make_decision("create_pr", &task.autopilot_level);
            decisions.push(pr_decision.clone());

            if pr_decision.action == "create_pr" {
                if let Some(gh) = &self.github {
                    let files_refs: Vec<&str> = files_created.iter().map(|s| s.as_str()).collect();

                    match gh.full_cycle_automation(
                        &task.task_id,
                        &task.description,
                        &files_refs,
                        matches!(task.autopilot_level, AutopilotLevel::Full),
                    ) {
                        Ok(result) => {
                            pr_url = result.pr_url;
                            info!("PR created: {:?}", pr_url);
                            true
                        }
                        Err(e) => {
                            warn!("Failed to create PR: {}", e);
                            false
                        }
                    }
                } else {
                    false
                }
            } else {
                false
            }
        } else {
            false
        };

        // Step 3: Deploy to OpenChoreo if requested
        if deploy && matches!(task.autopilot_level, AutopilotLevel::Full) {
            let deploy_decision = self.make_decision("deploy", &task.autopilot_level);
            decisions.push(deploy_decision.clone());

            if deploy_decision.action == "deploy" && self.choreo.is_some() {
                if let Some(choreo) = &self.choreo {
                    let config = DeploymentConfig {
                        project_name: "ai-pdlc-factory".to_string(),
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
                            &config,
                            &[
                                Environment::Development,
                                Environment::Staging,
                                Environment::Production,
                            ],
                        )
                        .await
                    {
                        Ok(result) => {
                            info!("Deployment complete: {}", result.message);
                        }
                        Err(e) => {
                            warn!("Deployment failed: {}", e);
                        }
                    }
                }
            }
        }

        Ok(AutopilotResult {
            success: generation_result.validation.ok && (pr_created || !create_pr),
            task_id: task.task_id.clone(),
            files_created,
            validation_passed: generation_result.validation.ok,
            pr_created,
            pr_url,
            execution_time_secs: start.elapsed().as_secs_f64(),
            decisions,
            error: None,
        })
    }

    /// Make automated decision based on autopilot level
    fn make_decision(&self, decision_point: &str, autopilot_level: &AutopilotLevel) -> Decision {
        let timestamp = chrono::Utc::now().to_rfc3339();

        match decision_point {
            "validation_passed" => Decision {
                timestamp,
                point: decision_point.to_string(),
                action: "proceed".to_string(),
                reason: "Validation passed successfully".to_string(),
                requires_human: false,
            },

            "validation_failed" => Decision {
                timestamp,
                point: decision_point.to_string(),
                action: if matches!(autopilot_level, AutopilotLevel::Full) {
                    "retry"
                } else {
                    "pause"
                }
                .to_string(),
                reason: if matches!(autopilot_level, AutopilotLevel::Full) {
                    "Full autopilot: retry with feedback".to_string()
                } else {
                    "Validation failed, human review required".to_string()
                },
                requires_human: !matches!(autopilot_level, AutopilotLevel::Full),
            },

            "create_pr" => Decision {
                timestamp,
                point: decision_point.to_string(),
                action: "create_pr".to_string(),
                reason: "Creating PR for review".to_string(),
                requires_human: matches!(autopilot_level, AutopilotLevel::ReviewPause),
            },

            "deploy" => Decision {
                timestamp,
                point: decision_point.to_string(),
                action: if matches!(autopilot_level, AutopilotLevel::Full) {
                    "deploy"
                } else {
                    "pause"
                }
                .to_string(),
                reason: if matches!(autopilot_level, AutopilotLevel::Full) {
                    "Full autopilot: deploying to all environments".to_string()
                } else {
                    "Manual approval required for deployment".to_string()
                },
                requires_human: !matches!(autopilot_level, AutopilotLevel::Full),
            },

            _ => Decision {
                timestamp,
                point: decision_point.to_string(),
                action: "pause".to_string(),
                reason: format!("Unknown decision point: {}", decision_point),
                requires_human: true,
            },
        }
    }

    /// Check system availability
    pub fn check_availability(&self) -> SystemAvailability {
        SystemAvailability {
            openhands: self.openhands.is_some(),
            github: self.github.is_some(),
            kata: self.kata.is_some(),
            openchoreo: self.choreo.is_some(),
        }
    }
}

/// System component availability
#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct SystemAvailability {
    pub openhands: bool,
    pub github: bool,
    pub kata: bool,
    pub openchoreo: bool,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn test_autopilot_initialization() {
        let autopilot = CodexAutopilot::new(".").await.unwrap();
        let availability = autopilot.check_availability();

        println!("System availability: {:#?}", availability);
    }
}
