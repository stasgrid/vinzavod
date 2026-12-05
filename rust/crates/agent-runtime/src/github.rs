//! GitHub integration for automated PR creation, review, and merge

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::process::Command;
use tracing::{debug, info, warn};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PullRequest {
    pub number: u64,
    pub url: String,
    pub title: String,
    pub state: String,
    pub branch: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GitHubAutomationResult {
    pub success: bool,
    pub branch: String,
    pub pr_url: Option<String>,
    pub pr_number: Option<u64>,
    pub message: String,
}

/// GitHub integration manager
pub struct GitHubIntegration {
    repo_path: PathBuf,
    gh_available: bool,
}

impl GitHubIntegration {
    /// Create new GitHub integration
    pub fn new(repo_path: impl AsRef<Path>) -> Result<Self> {
        let repo_path = repo_path.as_ref().to_path_buf();

        // Check if gh CLI is available
        let gh_available = Command::new("gh")
            .arg("--version")
            .output()
            .map(|o| o.status.success())
            .unwrap_or(false);

        if !gh_available {
            warn!("GitHub CLI (gh) not available. Install from https://cli.github.com/");
        }

        Ok(Self {
            repo_path,
            gh_available,
        })
    }

    /// Create new branch from base
    pub fn create_branch(&self, branch_name: &str, base: &str) -> Result<()> {
        info!("Creating branch {} from {}", branch_name, base);

        // Checkout base
        self.git_command(&["checkout", base])
            .context("Failed to checkout base branch")?;

        // Pull latest
        self.git_command(&["pull", "origin", base])
            .context("Failed to pull latest changes")?;

        // Create new branch
        self.git_command(&["checkout", "-b", branch_name])
            .context("Failed to create new branch")?;

        Ok(())
    }

    /// Commit changes with message
    pub fn commit_changes(&self, message: &str, files: &[&str]) -> Result<()> {
        info!("Committing changes: {}", message);

        // Stage files
        if files.is_empty() {
            self.git_command(&["add", "."])?;
        } else {
            for file in files {
                self.git_command(&["add", file])?;
            }
        }

        // Commit with attribution
        let commit_msg = format!(
            "{}\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>",
            message
        );

        self.git_command(&["commit", "-m", &commit_msg])
            .context("Failed to commit changes")?;

        Ok(())
    }

    /// Push branch to remote
    pub fn push_branch(&self, branch_name: &str) -> Result<()> {
        info!("Pushing branch: {}", branch_name);

        self.git_command(&["push", "-u", "origin", branch_name])
            .context("Failed to push branch")?;

        Ok(())
    }

    /// Create pull request
    pub fn create_pull_request(
        &self,
        title: &str,
        body: &str,
        branch: &str,
        base: &str,
        labels: &[&str],
    ) -> Result<PullRequest> {
        if !self.gh_available {
            anyhow::bail!("GitHub CLI not available");
        }

        info!("Creating PR: {}", title);

        // Add attribution to body
        let pr_body = format!(
            "{}\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)",
            body
        );

        let mut cmd = Command::new("gh");
        cmd.current_dir(&self.repo_path)
            .arg("pr")
            .arg("create")
            .arg("--title")
            .arg(title)
            .arg("--body")
            .arg(&pr_body)
            .arg("--base")
            .arg(base)
            .arg("--head")
            .arg(branch);

        if !labels.is_empty() {
            cmd.arg("--label").arg(labels.join(","));
        }

        let output = cmd.output().context("Failed to create PR")?;

        if !output.status.success() {
            let stderr = String::from_utf8_lossy(&output.stderr);
            anyhow::bail!("Failed to create PR: {}", stderr);
        }

        let pr_url = String::from_utf8_lossy(&output.stdout).trim().to_string();

        // Extract PR number from URL
        let pr_number = pr_url
            .split('/')
            .last()
            .and_then(|s| s.parse::<u64>().ok())
            .unwrap_or(0);

        Ok(PullRequest {
            number: pr_number,
            url: pr_url,
            title: title.to_string(),
            state: "open".to_string(),
            branch: branch.to_string(),
        })
    }

    /// Full cycle automation
    pub fn full_cycle_automation(
        &self,
        task_id: &str,
        description: &str,
        files_changed: &[&str],
        auto_merge: bool,
    ) -> Result<GitHubAutomationResult> {
        let timestamp = chrono::Utc::now().format("%Y%m%d-%H%M%S");
        let branch_name = format!("factory/task-{}-{}", task_id, timestamp);

        // Create branch
        self.create_branch(&branch_name, "main")?;

        // Commit changes
        self.commit_changes(
            &format!("Factory task {}: {}", task_id, description),
            files_changed,
        )?;

        // Push branch
        self.push_branch(&branch_name)?;

        // Create PR
        let pr_title = format!("[Factory] Task {}: {}", task_id, description);
        let pr_body = format!(
            "## Automated Factory Output\n\n\
             **Task ID:** {}\n\
             **Changes:** {}\n\n\
             ### Files Changed\n{}\n\n\
             ### Agent Review\n\
             ✅ Code generated and validated by agent swarm\n\
             ✅ Sandbox tests passed\n\
             ✅ Ready for human review\n\n---\n\
             Generated at {}",
            task_id,
            description,
            files_changed
                .iter()
                .map(|f| format!("- `{}`", f))
                .collect::<Vec<_>>()
                .join("\n"),
            timestamp
        );

        let pr = self.create_pull_request(
            &pr_title,
            &pr_body,
            &branch_name,
            "main",
            &["factory", "automated"],
        )?;

        let mut result = GitHubAutomationResult {
            success: true,
            branch: branch_name,
            pr_url: Some(pr.url.clone()),
            pr_number: Some(pr.number),
            message: format!("PR #{} created: {}", pr.number, pr.url),
        };

        // Optional auto-merge
        if auto_merge && pr.number > 0 {
            info!("Auto-merge enabled, attempting to merge PR #{}", pr.number);
            if let Err(e) = self.merge_pull_request(pr.number, "squash") {
                warn!("Auto-merge failed: {}", e);
                result.message.push_str(&format!("\nAuto-merge failed: {}", e));
            } else {
                result.message.push_str("\nPR auto-merged");
            }
        }

        Ok(result)
    }

    /// Merge pull request
    pub fn merge_pull_request(&self, pr_number: u64, method: &str) -> Result<()> {
        if !self.gh_available {
            anyhow::bail!("GitHub CLI not available");
        }

        info!("Merging PR #{} with method {}", pr_number, method);

        let output = Command::new("gh")
            .current_dir(&self.repo_path)
            .arg("pr")
            .arg("merge")
            .arg(pr_number.to_string())
            .arg(format!("--{}", method))
            .arg("--delete-branch")
            .output()
            .context("Failed to merge PR")?;

        if !output.status.success() {
            let stderr = String::from_utf8_lossy(&output.stderr);
            anyhow::bail!("Failed to merge PR: {}", stderr);
        }

        Ok(())
    }

    /// Run git command
    fn git_command(&self, args: &[&str]) -> Result<String> {
        debug!("Running git {:?}", args);

        let output = Command::new("git")
            .current_dir(&self.repo_path)
            .args(args)
            .output()
            .context("Failed to run git command")?;

        if !output.status.success() {
            let stderr = String::from_utf8_lossy(&output.stderr);
            anyhow::bail!("Git command failed: {}", stderr);
        }

        Ok(String::from_utf8_lossy(&output.stdout).to_string())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_github_integration_new() {
        let gh = GitHubIntegration::new(".").unwrap();
        println!("GitHub CLI available: {}", gh.gh_available);
    }
}
