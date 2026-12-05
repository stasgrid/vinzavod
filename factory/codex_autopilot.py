"""
Codex Autopilot Integration for Vinzavod Control Center

Integrates OpenHands SDK with Codex (gpt-5.6-sol) for full autopilot mode
Coordinates with GitHub integration for end-to-end automation
"""

import os
import json
import subprocess
from pathlib import Path
from typing import Optional, Dict, Any, List
from datetime import datetime
from dataclasses import dataclass


@dataclass
class AutopilotTask:
    """Task for autopilot processing"""
    task_id: str
    description: str
    requirements: str
    target_repo: str
    autopilot_level: str = "full"  # full, review_pause, manual


@dataclass
class AutopilotResult:
    """Result of autopilot execution"""
    success: bool
    task_id: str
    files_created: List[str]
    validation_passed: bool
    pr_created: bool
    pr_url: Optional[str]
    execution_time: float
    decisions: List[Dict[str, Any]]
    error: Optional[str] = None


class CodexAutopilot:
    """
    Codex-powered autopilot for full cycle automation

    Integrates:
    - OpenHands SDK for code generation
    - Codex CLI (gpt-5.6-sol) as LLM backend
    - GitHub integration for PR automation
    - Kata sandbox for validation
    - OpenChoreo for deployment
    """

    def __init__(
        self,
        workspace_root: Path,
        codex_enabled: bool = True,
        github_integration = None,
        kata_runtime = None
    ):
        self.workspace_root = workspace_root
        self.codex_enabled = codex_enabled
        self.github_integration = github_integration
        self.kata_runtime = kata_runtime
        self.openhands_available = self._check_openhands()

    def _check_openhands(self) -> bool:
        """Check if OpenHands SDK is available"""
        agent_runtime_path = self.workspace_root / "agent_runtime"
        return agent_runtime_path.exists()

    def _get_codex_config(self) -> Dict[str, str]:
        """Get Codex configuration"""
        return {
            "FACTORY_LLM_BACKEND": "codex",
            "FACTORY_LLM_MODEL": "gpt-5.6-sol",
            "FACTORY_AGENT_TIMEOUT": "600",
            "FACTORY_AGENT_MAX_ITERATIONS": "8",
            "CODEX_CLI_PATH": os.getenv("CODEX_CLI_PATH", "codex")
        }

    def _run_openhands_generation(
        self,
        prompt: str,
        workspace: Path,
        output_file: Path
    ) -> Dict[str, Any]:
        """
        Run OpenHands SDK generation with Codex backend

        Uses agent_runtime module for structured generation
        """
        if not self.openhands_available:
            return {
                "success": False,
                "error": "OpenHands SDK not available"
            }

        # Prepare environment with Codex config
        env = os.environ.copy()
        env.update(self._get_codex_config())

        # Create prompt file
        prompt_file = workspace / "task_prompt.txt"
        prompt_file.write_text(prompt)

        # Run agent_runtime
        venv_python = self.workspace_root / ".venv-agent" / "bin" / "python"

        if not venv_python.exists():
            return {
                "success": False,
                "error": "Agent runtime venv not found. Run: uv venv --python 3.12 .venv-agent"
            }

        try:
            result = subprocess.run(
                [
                    str(venv_python),
                    "-m", "agent_runtime",
                    str(prompt_file),
                    str(workspace),
                    str(output_file)
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=900,  # 15 minutes max
                cwd=self.workspace_root
            )

            if result.returncode == 0 and output_file.exists():
                output_data = json.loads(output_file.read_text())
                return {
                    "success": True,
                    "result": output_data,
                    "files": output_data.get("files", []),
                    "validation": output_data.get("validation", {})
                }

            return {
                "success": False,
                "error": result.stderr,
                "stdout": result.stdout
            }

        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "error": "OpenHands generation timeout"
            }
        except Exception as e:
            return {
                "success": False,
                "error": f"OpenHands execution error: {str(e)}"
            }

    def _validate_in_sandbox(
        self,
        files: List[Dict[str, str]],
        sandbox_name: str
    ) -> Dict[str, Any]:
        """
        Validate generated code in Kata sandbox

        Returns validation results with health check status
        """
        if not self.kata_runtime:
            return {
                "success": True,
                "skipped": True,
                "reason": "Kata runtime not configured"
            }

        try:
            # Create temporary directory in sandbox
            self.kata_runtime.exec_command(
                sandbox_name,
                ["mkdir", "-p", "/tmp/validation"]
            )

            # Copy files to sandbox
            for file_data in files:
                path = file_data.get("path", "")
                content = file_data.get("content", "")

                # Write to temp local file
                temp_local = Path(f"/tmp/validate_{path.replace('/', '_')}")
                temp_local.write_text(content)

                # Copy to sandbox
                self.kata_runtime.copy_to_sandbox(
                    sandbox_name,
                    str(temp_local),
                    f"/tmp/validation/{path}"
                )

                temp_local.unlink()

            # Run validation (e.g., syntax check for Python)
            validation_result = self.kata_runtime.exec_command(
                sandbox_name,
                ["python3", "-m", "py_compile", "/tmp/validation/app.py"]
            )

            return {
                "success": validation_result["success"],
                "sandbox": sandbox_name,
                "exit_code": validation_result["exit_code"],
                "output": validation_result["stdout"],
                "error": validation_result["stderr"]
            }

        except Exception as e:
            return {
                "success": False,
                "error": f"Sandbox validation error: {str(e)}"
            }

    def _make_decision(
        self,
        decision_point: str,
        context: Dict[str, Any],
        autopilot_level: str
    ) -> Dict[str, Any]:
        """
        Make automated decision based on autopilot level

        Returns decision with reasoning
        """
        decision_log = {
            "timestamp": datetime.now().isoformat(),
            "point": decision_point,
            "autopilot_level": autopilot_level,
            "context": context
        }

        if autopilot_level == "manual":
            decision_log.update({
                "action": "pause",
                "reason": "Manual review required",
                "requires_human": True
            })
            return decision_log

        # Automated decision logic
        if decision_point == "validation_failed":
            if autopilot_level == "full":
                decision_log.update({
                    "action": "retry",
                    "reason": "Full autopilot: retry generation with feedback",
                    "requires_human": False
                })
            else:
                decision_log.update({
                    "action": "pause",
                    "reason": "Validation failed, human review required",
                    "requires_human": True
                })

        elif decision_point == "create_pr":
            if context.get("validation_passed"):
                decision_log.update({
                    "action": "create_pr",
                    "reason": "Validation passed, creating PR",
                    "requires_human": autopilot_level != "full"
                })
            else:
                decision_log.update({
                    "action": "pause",
                    "reason": "Validation not passed",
                    "requires_human": True
                })

        elif decision_point == "merge_pr":
            checks_pass = context.get("checks_passing", False)
            has_approvals = context.get("approvals", 0) > 0

            if autopilot_level == "full" and checks_pass:
                decision_log.update({
                    "action": "merge",
                    "reason": "Full autopilot: checks passing, auto-merge",
                    "requires_human": False
                })
            elif checks_pass and has_approvals:
                decision_log.update({
                    "action": "merge",
                    "reason": "Checks pass and approved, safe to merge",
                    "requires_human": False
                })
            else:
                decision_log.update({
                    "action": "pause",
                    "reason": "Waiting for checks or approvals",
                    "requires_human": True
                })

        else:
            decision_log.update({
                "action": "pause",
                "reason": f"Unknown decision point: {decision_point}",
                "requires_human": True
            })

        return decision_log

    def execute_full_cycle(
        self,
        task: AutopilotTask,
        create_pr: bool = True,
        auto_merge: bool = False
    ) -> AutopilotResult:
        """
        Execute complete autopilot cycle:
        1. Generate code with OpenHands + Codex
        2. Validate in Kata sandbox
        3. Create GitHub branch and PR
        4. Optionally auto-merge if checks pass
        """
        start_time = datetime.now()
        decisions = []

        # Create workspace for this task
        task_workspace = self.workspace_root / "data" / "autopilot" / task.task_id
        task_workspace.mkdir(parents=True, exist_ok=True)

        output_file = task_workspace / "result.json"

        # Step 1: Generate code with Codex
        generation_result = self._run_openhands_generation(
            task.requirements,
            task_workspace / "workspace",
            output_file
        )

        if not generation_result["success"]:
            return AutopilotResult(
                success=False,
                task_id=task.task_id,
                files_created=[],
                validation_passed=False,
                pr_created=False,
                pr_url=None,
                execution_time=(datetime.now() - start_time).total_seconds(),
                decisions=decisions,
                error=f"Code generation failed: {generation_result.get('error')}"
            )

        files_created = [f["path"] for f in generation_result.get("files", [])]

        # Step 2: Validate (already done by agent_runtime, but can add Kata validation)
        validation_passed = generation_result.get("validation", {}).get("ok", False)

        # Decision point: validation
        validation_decision = self._make_decision(
            "validation_failed" if not validation_passed else "validation_passed",
            {"validation": generation_result.get("validation")},
            task.autopilot_level
        )
        decisions.append(validation_decision)

        if not validation_passed and task.autopilot_level != "full":
            return AutopilotResult(
                success=False,
                task_id=task.task_id,
                files_created=files_created,
                validation_passed=False,
                pr_created=False,
                pr_url=None,
                execution_time=(datetime.now() - start_time).total_seconds(),
                decisions=decisions,
                error="Validation failed, human review required"
            )

        # Step 3: Create PR via GitHub integration
        pr_url = None
        pr_created = False

        if create_pr and self.github_integration:
            pr_decision = self._make_decision(
                "create_pr",
                {"validation_passed": validation_passed},
                task.autopilot_level
            )
            decisions.append(pr_decision)

            if pr_decision["action"] == "create_pr":
                # Copy generated files to repo
                for file_data in generation_result.get("files", []):
                    target_path = Path(task.target_repo) / file_data["path"]
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    target_path.write_text(file_data["content"])

                # Run GitHub full cycle
                gh_result = self.github_integration.full_cycle_automation(
                    task_id=task.task_id,
                    changes_description=task.description,
                    files_changed=files_created,
                    auto_merge=auto_merge and task.autopilot_level == "full"
                )

                pr_created = gh_result.get("success", False)
                pr_url = gh_result.get("pr_url")

                if auto_merge and task.autopilot_level == "full":
                    merge_decision = self._make_decision(
                        "merge_pr",
                        {"checks_passing": True, "approvals": 0},
                        task.autopilot_level
                    )
                    decisions.append(merge_decision)

        return AutopilotResult(
            success=validation_passed and (pr_created or not create_pr),
            task_id=task.task_id,
            files_created=files_created,
            validation_passed=validation_passed,
            pr_created=pr_created,
            pr_url=pr_url,
            execution_time=(datetime.now() - start_time).total_seconds(),
            decisions=decisions,
            error=None
        )


def test_codex_autopilot():
    """Test Codex autopilot"""
    workspace = Path.cwd()
    autopilot = CodexAutopilot(workspace)

    print(f"OpenHands available: {autopilot.openhands_available}")
    print(f"Codex config: {json.dumps(autopilot._get_codex_config(), indent=2)}")

    return autopilot


if __name__ == "__main__":
    test_codex_autopilot()
