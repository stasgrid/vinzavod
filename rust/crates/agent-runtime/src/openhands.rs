//! OpenHands SDK integration with Codex backend

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::process::Command;
use tokio::process::Command as TokioCommand;
use tracing::{debug, info, warn};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GenerationConfig {
    pub model: String,
    pub backend: String,
    pub timeout_secs: u64,
    pub max_iterations: u32,
}

impl Default for GenerationConfig {
    fn default() -> Self {
        Self {
            model: "gpt-5.6-sol".to_string(),
            backend: "codex".to_string(),
            timeout_secs: 600,
            max_iterations: 8,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GenerationResult {
    pub success: bool,
    pub files: Vec<GeneratedFile>,
    pub validation: ValidationResult,
    pub model: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GeneratedFile {
    pub path: String,
    pub content: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ValidationResult {
    pub ok: bool,
    pub health_status: u16,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub runtime: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub actor: Option<String>,
}

/// OpenHands SDK runner with Codex backend
pub struct OpenHandsRunner {
    workspace_root: PathBuf,
    venv_python: PathBuf,
}

impl OpenHandsRunner {
    /// Create new OpenHands runner
    pub fn new(workspace_root: impl AsRef<Path>) -> Result<Self> {
        let workspace_root = workspace_root.as_ref().to_path_buf();
        let venv_python = workspace_root.join(".venv-agent/bin/python");

        if !venv_python.exists() {
            anyhow::bail!(
                "Agent runtime venv not found at {}. Run: uv venv --python 3.12 .venv-agent",
                venv_python.display()
            );
        }

        Ok(Self {
            workspace_root,
            venv_python,
        })
    }

    /// Check if OpenHands runtime is available
    pub fn is_available(&self) -> bool {
        self.workspace_root.join("agent_runtime").exists() && self.venv_python.exists()
    }

    /// Run OpenHands generation with Codex backend
    pub async fn generate(
        &self,
        prompt: &str,
        workspace: impl AsRef<Path>,
        config: GenerationConfig,
    ) -> Result<GenerationResult> {
        let workspace = workspace.as_ref();
        let prompt_file = workspace.join("task_prompt.txt");
        let output_file = workspace.join("result.json");

        // Ensure workspace exists
        tokio::fs::create_dir_all(workspace).await?;

        // Write prompt
        tokio::fs::write(&prompt_file, prompt).await?;

        info!(
            "Running OpenHands generation with {} ({})",
            config.model, config.backend
        );

        // Prepare environment with Codex config
        let mut cmd = TokioCommand::new(&self.venv_python);
        cmd.current_dir(&self.workspace_root)
            .arg("-m")
            .arg("agent_runtime")
            .arg(&prompt_file)
            .arg(workspace)
            .arg(&output_file)
            .env("FACTORY_LLM_BACKEND", &config.backend)
            .env("FACTORY_LLM_MODEL", &config.model)
            .env("FACTORY_AGENT_TIMEOUT", config.timeout_secs.to_string())
            .env("FACTORY_AGENT_MAX_ITERATIONS", config.max_iterations.to_string());

        // Set Codex CLI path if available
        if let Ok(codex_path) = std::env::var("CODEX_CLI_PATH") {
            cmd.env("CODEX_CLI_PATH", codex_path);
        }

        debug!("Executing: {:?}", cmd);

        // Run with timeout
        let output = tokio::time::timeout(
            std::time::Duration::from_secs(config.timeout_secs + 60),
            cmd.output(),
        )
        .await
        .context("OpenHands execution timeout")??;

        if !output.status.success() {
            let stderr = String::from_utf8_lossy(&output.stderr);
            warn!("OpenHands failed: {}", stderr);

            return Ok(GenerationResult {
                success: false,
                files: vec![],
                validation: ValidationResult {
                    ok: false,
                    health_status: 0,
                    runtime: None,
                    actor: None,
                },
                model: config.model,
                error: Some(stderr.to_string()),
            });
        }

        // Read result
        let result_json = tokio::fs::read_to_string(&output_file)
            .await
            .context("Failed to read generation result")?;

        let result: GenerationResult = serde_json::from_str(&result_json)
            .context("Failed to parse generation result")?;

        info!(
            "Generation complete: {} files, validation: {}",
            result.files.len(),
            result.validation.ok
        );

        Ok(result)
    }

    /// Generate and save files to target directory
    pub async fn generate_and_save(
        &self,
        prompt: &str,
        target_dir: impl AsRef<Path>,
        config: GenerationConfig,
    ) -> Result<GenerationResult> {
        let target_dir = target_dir.as_ref();
        let temp_workspace = tempfile::tempdir()?;

        // Generate
        let result = self.generate(prompt, temp_workspace.path(), config).await?;

        if !result.success {
            return Ok(result);
        }

        // Save files to target directory
        tokio::fs::create_dir_all(target_dir).await?;

        for file in &result.files {
            let target_path = target_dir.join(&file.path);

            // Create parent directories
            if let Some(parent) = target_path.parent() {
                tokio::fs::create_dir_all(parent).await?;
            }

            tokio::fs::write(&target_path, &file.content).await?;
            info!("Saved: {}", target_path.display());
        }

        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_openhands_runner_new() {
        let workspace = PathBuf::from(".");
        match OpenHandsRunner::new(&workspace) {
            Ok(runner) => {
                println!("OpenHands available: {}", runner.is_available());
            }
            Err(e) => {
                println!("OpenHands not available: {}", e);
            }
        }
    }

    #[tokio::test]
    #[ignore] // Requires OpenHands venv and Codex CLI
    async fn test_openhands_generation() {
        let runner = OpenHandsRunner::new(".").unwrap();
        let config = GenerationConfig::default();

        let prompt = "Create a simple Flask app that returns 'Hello, World!' on the root endpoint";
        let workspace = tempfile::tempdir().unwrap();

        let result = runner.generate(prompt, workspace.path(), config).await.unwrap();

        assert!(result.success);
        assert!(!result.files.is_empty());
        assert!(result.validation.ok);
    }
}
