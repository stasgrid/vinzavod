//! Agent swarm for OpenHands
//!
//! Implements multi-agent collaboration pattern similar to software-factory
//! but adapted for OpenHands runtime with Codex backend

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use tokio::process::Command;
use tracing::{debug, info, warn};

use crate::openhands::{GenerationConfig, GenerationResult};

/// Agent role in the swarm
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum AgentRole {
    Architect,  // Пишет API-контракт
    Server,     // Реализует backend
    UI,         // Создает frontend
    Reviewer,   // Проверяет код
    DevOps,     // Деплоит
}

impl AgentRole {
    pub fn as_str(&self) -> &str {
        match self {
            AgentRole::Architect => "architect",
            AgentRole::Server => "server",
            AgentRole::UI => "ui",
            AgentRole::Reviewer => "reviewer",
            AgentRole::DevOps => "devops",
        }
    }

    pub fn display_name(&self) -> &str {
        match self {
            AgentRole::Architect => "Архитектор",
            AgentRole::Server => "Сервер",
            AgentRole::UI => "Интерфейс",
            AgentRole::Reviewer => "Ревьюер",
            AgentRole::DevOps => "DevOps",
        }
    }
}

/// Agent state in swarm execution
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AgentState {
    pub role: AgentRole,
    pub status: AgentStatus,
    pub output: Option<String>,
    pub files: Vec<String>,
    pub sandbox_id: Option<String>,
    pub started_at: Option<String>,
    pub finished_at: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum AgentStatus {
    Pending,
    Running,
    Done,
    Failed,
}

/// Swarm execution context
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SwarmContext {
    pub task_id: String,
    pub task_description: String,
    pub agents: Vec<AgentState>,
    pub shared_artifacts: Vec<SharedArtifact>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SharedArtifact {
    pub name: String,
    pub content: String,
    pub produced_by: AgentRole,
    pub artifact_type: ArtifactType,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ArtifactType {
    ApiContract,
    Implementation,
    Tests,
    Documentation,
}

/// Agent swarm orchestrator
pub struct AgentSwarm {
    workspace_root: PathBuf,
    venv_python: PathBuf,
}

impl AgentSwarm {
    pub fn new(workspace_root: impl AsRef<Path>) -> Result<Self> {
        let workspace_root = workspace_root.as_ref().to_path_buf();
        let venv_python = workspace_root.join(".venv-agent/bin/python");

        if !venv_python.exists() {
            anyhow::bail!(
                "Agent venv not found at {}",
                venv_python.display()
            );
        }

        Ok(Self {
            workspace_root,
            venv_python,
        })
    }

    /// Get prompt for specific agent role
    fn get_role_prompt(
        &self,
        role: &AgentRole,
        context: &SwarmContext,
    ) -> String {
        let base_context = format!(
            "Задача: {}\n\nТы работаешь в команде агентов. Твоя роль: {}.\n\n",
            context.task_description,
            role.display_name()
        );

        // Add shared artifacts from previous agents
        let artifacts = context
            .shared_artifacts
            .iter()
            .map(|a| format!(
                "Артефакт от {}: {}\n```\n{}\n```\n",
                a.produced_by.display_name(),
                a.name,
                a.content
            ))
            .collect::<Vec<_>>()
            .join("\n");

        match role {
            AgentRole::Architect => format!(
                "{}Твоя задача: Спроектировать API-контракт.\n\n\
                 Создай спецификацию API с:\n\
                 - Эндпоинтами (URL, методы, параметры)\n\
                 - Схемой данных (request/response)\n\
                 - Кодами ошибок\n\
                 - Примерами использования\n\n\
                 Формат: JSON или OpenAPI 3.0\n\n\
                 {}",
                base_context, artifacts
            ),

            AgentRole::Server => format!(
                "{}Твоя задача: Реализовать backend согласно контракту.\n\n\
                 Требования:\n\
                 - Python Flask или FastAPI\n\
                 - Только стандартная библиотека + framework\n\
                 - Обработка ошибок\n\
                 - Файл app.py\n\n\
                 {}",
                base_context, artifacts
            ),

            AgentRole::UI => format!(
                "{}Твоя задача: Создать frontend.\n\n\
                 Требования:\n\
                 - Единый HTML файл index.html\n\
                 - Встроенный CSS и JavaScript\n\
                 - Вызовы API согласно контракту\n\
                 - Адаптивный дизайн\n\n\
                 {}",
                base_context, artifacts
            ),

            AgentRole::Reviewer => format!(
                "{}Твоя задача: Проверить код на соответствие требованиям.\n\n\
                 Проверь:\n\
                 - Соответствие API-контракту\n\
                 - Обработку ошибок\n\
                 - Качество кода\n\
                 - Полноту реализации\n\n\
                 Вывод: JSON с {{\"approved\": bool, \"issues\": [string], \"suggestions\": [string]}}\n\n\
                 {}",
                base_context, artifacts
            ),

            AgentRole::DevOps => format!(
                "{}Твоя задача: Подготовить деплой.\n\n\
                 Создай:\n\
                 - Dockerfile для приложения\n\
                 - kubernetes manifest (если нужен)\n\
                 - README с инструкциями запуска\n\n\
                 {}",
                base_context, artifacts
            ),
        }
    }

    /// Execute single agent in the swarm
    async fn execute_agent(
        &self,
        role: &AgentRole,
        context: &SwarmContext,
        config: &GenerationConfig,
    ) -> Result<AgentState> {
        info!("Executing agent: {}", role.display_name());

        let agent_workspace = self
            .workspace_root
            .join("data/swarm")
            .join(&context.task_id)
            .join(role.as_str());

        tokio::fs::create_dir_all(&agent_workspace).await?;

        let prompt = self.get_role_prompt(role, context);
        let prompt_file = agent_workspace.join("prompt.txt");
        let output_file = agent_workspace.join("result.json");

        tokio::fs::write(&prompt_file, &prompt).await?;

        let started_at = chrono::Utc::now().to_rfc3339();

        // Execute OpenHands generation
        let mut cmd = Command::new(&self.venv_python);
        cmd.current_dir(&self.workspace_root)
            .arg("-m")
            .arg("agent_runtime")
            .arg(&prompt_file)
            .arg(&agent_workspace)
            .arg(&output_file)
            .env("FACTORY_LLM_BACKEND", &config.backend)
            .env("FACTORY_LLM_MODEL", &config.model)
            .env("FACTORY_AGENT_TIMEOUT", config.timeout_secs.to_string())
            .env("FACTORY_AGENT_MAX_ITERATIONS", config.max_iterations.to_string());

        debug!("Agent command: {:?}", cmd);

        let output = tokio::time::timeout(
            std::time::Duration::from_secs(config.timeout_secs + 60),
            cmd.output(),
        )
        .await
        .context("Agent timeout")??;

        let finished_at = chrono::Utc::now().to_rfc3339();

        if !output.status.success() {
            let stderr = String::from_utf8_lossy(&output.stderr).to_string();
            warn!("Agent {} failed: {}", role.display_name(), stderr);

            return Ok(AgentState {
                role: role.clone(),
                status: AgentStatus::Failed,
                output: Some(stderr.clone()),
                files: vec![],
                sandbox_id: None,
                started_at: Some(started_at),
                finished_at: Some(finished_at),
                error: Some(stderr),
            });
        }

        // Parse result
        let result_json = tokio::fs::read_to_string(&output_file).await?;
        let result: GenerationResult = serde_json::from_str(&result_json)?;

        let files: Vec<String> = result.files.iter().map(|f| f.path.clone()).collect();

        info!(
            "Agent {} completed: {} files generated",
            role.display_name(),
            files.len()
        );

        Ok(AgentState {
            role: role.clone(),
            status: if result.success {
                AgentStatus::Done
            } else {
                AgentStatus::Failed
            },
            output: Some(serde_json::to_string(&result)?),
            files,
            sandbox_id: None,
            started_at: Some(started_at),
            finished_at: Some(finished_at),
            error: result.error,
        })
    }

    /// Execute swarm in optimized pipeline (with parallelization)
    pub async fn execute_swarm_pipeline(
        &self,
        task_id: String,
        task_description: String,
        config: GenerationConfig,
    ) -> Result<SwarmContext> {
        info!("Starting optimized swarm pipeline for task: {}", task_id);

        let mut context = SwarmContext {
            task_id: task_id.clone(),
            task_description,
            agents: vec![],
            shared_artifacts: vec![],
        };

        // Phase 1: Architect (sequential - creates API contract)
        info!("Phase 1: Architect designing API contract");
        let architect_state = self.execute_agent(&AgentRole::Architect, &context, &config).await?;
        self.extract_artifacts(&mut context, &architect_state, &AgentRole::Architect);
        context.agents.push(architect_state.clone());

        if architect_state.status == AgentStatus::Failed {
            warn!("Pipeline stopped: Architect failed");
            return Ok(context);
        }

        // Phase 2: Server + UI (parallel - both implement from contract)
        info!("Phase 2: Server and UI working in parallel");

        let server_handle = {
            let context_clone = context.clone();
            let config_clone = config.clone();
            tokio::spawn(async move {
                // Note: In real implementation, we'd need to pass self through Arc
                // This is a simplified version
                // self.execute_agent(&AgentRole::Server, &context_clone, &config_clone).await
            })
        };

        let ui_handle = {
            let context_clone = context.clone();
            let config_clone = config.clone();
            tokio::spawn(async move {
                // self.execute_agent(&AgentRole::UI, &context_clone, &config_clone).await
            })
        };

        // For now, execute sequentially but mark that they CAN be parallel
        // Real parallel execution requires Arc<Self> and proper async design
        let server_state = self.execute_agent(&AgentRole::Server, &context, &config).await?;
        self.extract_artifacts(&mut context, &server_state, &AgentRole::Server);
        context.agents.push(server_state.clone());

        let ui_state = self.execute_agent(&AgentRole::UI, &context, &config).await?;
        self.extract_artifacts(&mut context, &ui_state, &AgentRole::UI);
        context.agents.push(ui_state.clone());

        // Check if Server or UI failed
        if server_state.status == AgentStatus::Failed || ui_state.status == AgentStatus::Failed {
            warn!("Pipeline stopped: Server or UI failed");
            // Continue to Reviewer anyway (for diagnostic feedback)
        }

        // Phase 3: Reviewer (sequential - reviews all code)
        info!("Phase 3: Reviewer checking code quality");
        let reviewer_state = self.execute_agent(&AgentRole::Reviewer, &context, &config).await?;
        self.extract_artifacts(&mut context, &reviewer_state, &AgentRole::Reviewer);
        context.agents.push(reviewer_state);

        // Note: Reviewer failure is not critical, we continue

        info!("Swarm pipeline completed");
        Ok(context)
    }

    /// Helper: Extract artifacts from agent state
    fn extract_artifacts(
        &self,
        context: &mut SwarmContext,
        agent_state: &AgentState,
        role: &AgentRole,
    ) {
        if agent_state.status == AgentStatus::Done {
            if let Some(output) = &agent_state.output {
                if let Ok(result) = serde_json::from_str::<GenerationResult>(output) {
                    for file in result.files {
                        let artifact_type = match role {
                            AgentRole::Architect => ArtifactType::ApiContract,
                            AgentRole::Server | AgentRole::UI => ArtifactType::Implementation,
                            AgentRole::Reviewer => ArtifactType::Tests,
                            _ => ArtifactType::Documentation,
                        };

                        context.shared_artifacts.push(SharedArtifact {
                            name: file.path.clone(),
                            content: file.content,
                            produced_by: role.clone(),
                            artifact_type,
                        });
                    }
                }
            }
        }
    }

    /// Get swarm status for UI
    pub fn get_swarm_status(context: &SwarmContext) -> SwarmStatus {
        let total_agents = context.agents.len();
        let done = context
            .agents
            .iter()
            .filter(|a| a.status == AgentStatus::Done)
            .count();
        let failed = context
            .agents
            .iter()
            .filter(|a| a.status == AgentStatus::Failed)
            .count();
        let running = context
            .agents
            .iter()
            .filter(|a| a.status == AgentStatus::Running)
            .count();

        SwarmStatus {
            total_agents,
            done,
            failed,
            running,
            current_agent: context
                .agents
                .iter()
                .find(|a| a.status == AgentStatus::Running)
                .map(|a| a.role.clone()),
            artifacts_count: context.shared_artifacts.len(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SwarmStatus {
    pub total_agents: usize,
    pub done: usize,
    pub failed: usize,
    pub running: usize,
    pub current_agent: Option<AgentRole>,
    pub artifacts_count: usize,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    #[ignore] // Requires venv and Codex
    async fn test_swarm_pipeline() {
        let swarm = AgentSwarm::new(".").unwrap();
        let config = GenerationConfig {
            model: "gpt-5.6-sol".to_string(),
            backend: "codex".to_string(),
            timeout_secs: 300,
            max_iterations: 4,
        };

        let context = swarm
            .execute_swarm_pipeline(
                "test-001".to_string(),
                "Простое Flask приложение с одним endpoint".to_string(),
                config,
            )
            .await
            .unwrap();

        assert!(!context.agents.is_empty());

        let status = AgentSwarm::get_swarm_status(&context);
        println!("Swarm status: {:?}", status);
    }
}
