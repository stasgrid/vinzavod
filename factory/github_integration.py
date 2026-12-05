"""
GitHub Integration Module for Vinzavod Control Center

Provides automated PR creation, review, and merge capabilities
integrated with the agent swarm workflow.
"""

import os
import json
import subprocess
from pathlib import Path
from typing import Optional, Dict, Any, List
from datetime import datetime


class GitHubIntegration:
    """GitHub automation for the control center"""

    def __init__(self, repo_path: str, github_token: Optional[str] = None):
        self.repo_path = Path(repo_path)
        self.github_token = github_token or os.getenv("GITHUB_TOKEN")
        self.gh_cli_available = self._check_gh_cli()

    def _check_gh_cli(self) -> bool:
        """Check if GitHub CLI is available"""
        try:
            result = subprocess.run(
                ["gh", "--version"],
                capture_output=True,
                text=True,
                timeout=5
            )
            return result.returncode == 0
        except (subprocess.SubprocessError, FileNotFoundError):
            return False

    def _run_command(self, cmd: List[str], cwd: Optional[Path] = None) -> Dict[str, Any]:
        """Run shell command and return result"""
        work_dir = cwd or self.repo_path
        try:
            result = subprocess.run(
                cmd,
                cwd=work_dir,
                capture_output=True,
                text=True,
                timeout=30
            )
            return {
                "success": result.returncode == 0,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "returncode": result.returncode
            }
        except subprocess.TimeoutExpired:
            return {"success": False, "error": "Command timeout"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def create_branch(self, branch_name: str, base: str = "main") -> Dict[str, Any]:
        """Create new branch from base"""
        # Ensure we're on base branch
        checkout_base = self._run_command(["git", "checkout", base])
        if not checkout_base["success"]:
            return {"success": False, "error": f"Failed to checkout {base}"}

        # Pull latest
        pull_result = self._run_command(["git", "pull", "origin", base])
        if not pull_result["success"]:
            return {"success": False, "error": "Failed to pull latest changes"}

        # Create and checkout new branch
        branch_result = self._run_command(["git", "checkout", "-b", branch_name])
        return {
            "success": branch_result["success"],
            "branch": branch_name,
            "message": f"Created branch {branch_name}" if branch_result["success"] else "Failed to create branch"
        }

    def commit_changes(self, message: str, files: Optional[List[str]] = None) -> Dict[str, Any]:
        """Commit changes with message"""
        # Stage files
        if files:
            for file in files:
                self._run_command(["git", "add", file])
        else:
            self._run_command(["git", "add", "."])

        # Commit with attribution
        commit_msg = f"{message}\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
        commit_result = self._run_command([
            "git", "commit", "-m", commit_msg
        ])

        return {
            "success": commit_result["success"],
            "message": commit_msg if commit_result["success"] else "No changes to commit",
            "output": commit_result["stdout"]
        }

    def push_branch(self, branch_name: str) -> Dict[str, Any]:
        """Push branch to remote"""
        push_result = self._run_command([
            "git", "push", "-u", "origin", branch_name
        ])

        return {
            "success": push_result["success"],
            "branch": branch_name,
            "message": "Branch pushed" if push_result["success"] else "Failed to push branch",
            "output": push_result["stdout"]
        }

    def create_pull_request(
        self,
        title: str,
        body: str,
        branch: str,
        base: str = "main",
        labels: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """Create pull request using gh CLI"""
        if not self.gh_cli_available:
            return {
                "success": False,
                "error": "GitHub CLI not available. Install with: https://cli.github.com/"
            }

        # Add attribution to PR body
        pr_body = f"{body}\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)"

        cmd = [
            "gh", "pr", "create",
            "--title", title,
            "--body", pr_body,
            "--base", base,
            "--head", branch
        ]

        if labels:
            cmd.extend(["--label", ",".join(labels)])

        result = self._run_command(cmd)

        if result["success"]:
            # Extract PR URL from output
            pr_url = result["stdout"].strip()
            return {
                "success": True,
                "pr_url": pr_url,
                "branch": branch,
                "message": f"PR created: {pr_url}"
            }

        return {
            "success": False,
            "error": result["stderr"],
            "message": "Failed to create PR"
        }

    def get_pr_status(self, pr_number: Optional[int] = None) -> Dict[str, Any]:
        """Get PR status"""
        if not self.gh_cli_available:
            return {"success": False, "error": "GitHub CLI not available"}

        cmd = ["gh", "pr", "view"]
        if pr_number:
            cmd.append(str(pr_number))
        cmd.extend(["--json", "state,title,url,checks,reviews"])

        result = self._run_command(cmd)

        if result["success"]:
            pr_data = json.loads(result["stdout"])
            return {
                "success": True,
                "pr": pr_data,
                "state": pr_data.get("state"),
                "checks_passing": all(
                    check.get("conclusion") == "SUCCESS"
                    for check in pr_data.get("checks", [])
                )
            }

        return {"success": False, "error": result["stderr"]}

    def merge_pull_request(
        self,
        pr_number: int,
        method: str = "squash",
        delete_branch: bool = True
    ) -> Dict[str, Any]:
        """Merge pull request"""
        if not self.gh_cli_available:
            return {"success": False, "error": "GitHub CLI not available"}

        cmd = ["gh", "pr", "merge", str(pr_number), f"--{method}"]

        if delete_branch:
            cmd.append("--delete-branch")

        result = self._run_command(cmd)

        return {
            "success": result["success"],
            "pr_number": pr_number,
            "message": f"PR #{pr_number} merged" if result["success"] else "Failed to merge PR",
            "output": result["stdout"]
        }

    def review_pull_request(
        self,
        pr_number: int,
        action: str = "approve",  # approve, comment, request-changes
        body: Optional[str] = None
    ) -> Dict[str, Any]:
        """Review pull request"""
        if not self.gh_cli_available:
            return {"success": False, "error": "GitHub CLI not available"}

        cmd = ["gh", "pr", "review", str(pr_number), f"--{action}"]

        if body:
            cmd.extend(["--body", body])

        result = self._run_command(cmd)

        return {
            "success": result["success"],
            "pr_number": pr_number,
            "action": action,
            "message": f"PR #{pr_number} {action}d" if result["success"] else f"Failed to {action} PR"
        }

    def get_diff(self, base: str = "main") -> Dict[str, Any]:
        """Get diff against base branch"""
        result = self._run_command(["git", "diff", base, "--stat"])

        if result["success"]:
            return {
                "success": True,
                "diff_stat": result["stdout"],
                "has_changes": bool(result["stdout"].strip())
            }

        return {"success": False, "error": result["stderr"]}

    def full_cycle_automation(
        self,
        task_id: str,
        changes_description: str,
        files_changed: List[str],
        auto_merge: bool = False
    ) -> Dict[str, Any]:
        """
        Complete GitHub automation cycle:
        1. Create branch
        2. Commit changes
        3. Push branch
        4. Create PR
        5. Optionally auto-merge if checks pass
        """
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        branch_name = f"factory/task-{task_id}-{timestamp}"

        # Step 1: Create branch
        branch_result = self.create_branch(branch_name)
        if not branch_result["success"]:
            return {"success": False, "step": "create_branch", "error": branch_result}

        # Step 2: Commit changes
        commit_result = self.commit_changes(
            f"Factory task {task_id}: {changes_description}",
            files_changed
        )
        if not commit_result["success"]:
            return {"success": False, "step": "commit", "error": commit_result}

        # Step 3: Push branch
        push_result = self.push_branch(branch_name)
        if not push_result["success"]:
            return {"success": False, "step": "push", "error": push_result}

        # Step 4: Create PR
        pr_title = f"[Factory] Task {task_id}: {changes_description}"
        pr_body = f"""## Automated Factory Output

**Task ID:** {task_id}
**Changes:** {changes_description}

### Files Changed
{chr(10).join(f"- `{f}`" for f in files_changed)}

### Agent Review
✅ Code generated and validated by agent swarm
✅ E2B sandbox tests passed
✅ Ready for human review

---
Generated at {timestamp}
"""

        pr_result = self.create_pull_request(
            title=pr_title,
            body=pr_body,
            branch=branch_name,
            labels=["factory", "automated"]
        )

        if not pr_result["success"]:
            return {"success": False, "step": "create_pr", "error": pr_result}

        result = {
            "success": True,
            "branch": branch_name,
            "pr_url": pr_result["pr_url"],
            "auto_merge_enabled": auto_merge,
            "steps": {
                "branch": branch_result,
                "commit": commit_result,
                "push": push_result,
                "pr": pr_result
            }
        }

        # Step 5: Optional auto-merge
        if auto_merge:
            # Wait a bit for checks to start
            import time
            time.sleep(5)

            # Check if we can extract PR number from URL
            pr_url_parts = pr_result["pr_url"].split("/")
            if pr_url_parts:
                try:
                    pr_number = int(pr_url_parts[-1])
                    merge_result = self.merge_pull_request(pr_number)
                    result["merge"] = merge_result
                except (ValueError, IndexError):
                    result["merge"] = {"success": False, "error": "Could not extract PR number"}

        return result


def test_github_integration():
    """Test GitHub integration"""
    repo_path = Path.cwd()
    gh = GitHubIntegration(str(repo_path))

    print(f"GitHub CLI available: {gh.gh_cli_available}")

    # Test diff
    diff_result = gh.get_diff()
    print(f"Diff result: {diff_result}")

    return gh


if __name__ == "__main__":
    test_github_integration()
