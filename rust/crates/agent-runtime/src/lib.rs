//! Agent runtime integration for vinzavod control center
//!
//! Контрольный центр винзавода - обертка и оркестратор полного пайплайна:
//! - OpenHands + Codex (монолитный режим или рой агентов)
//! - Kata sandbox (запуск, тестирование, проверки безопасности)
//! - GitHub automation (branch, commit, PR, merge)
//! - OpenChoreo deployment (dev → staging → production)

pub mod codex;
pub mod github;
pub mod kata;
pub mod openchoreo;
pub mod openhands;
pub mod orchestrator;
pub mod swarm;

use serde::{Deserialize, Serialize};
use std::path::PathBuf;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AutopilotConfig {
    pub workspace_root: PathBuf,
    pub codex_enabled: bool,
    pub github_enabled: bool,
    pub kata_enabled: bool,
    pub auto_merge: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AutopilotTask {
    pub task_id: String,
    pub description: String,
    pub requirements: String,
    pub target_repo: String,
    pub autopilot_level: AutopilotLevel,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum AutopilotLevel {
    Full,
    ReviewPause,
    Manual,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AutopilotResult {
    pub success: bool,
    pub task_id: String,
    pub files_created: Vec<String>,
    pub validation_passed: bool,
    pub pr_created: bool,
    pub pr_url: Option<String>,
    pub execution_time_secs: f64,
    pub decisions: Vec<Decision>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Decision {
    pub timestamp: String,
    pub point: String,
    pub action: String,
    pub reason: String,
    pub requires_human: bool,
}
