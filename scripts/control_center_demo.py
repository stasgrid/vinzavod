#!/usr/bin/env python3
"""
Vinzavod Control Center Full Cycle Demo

Demonstrates end-to-end automation:
1. OpenHands + Codex code generation
2. Kata sandbox validation
3. GitHub PR creation
4. OpenChoreo deployment (dev → staging → production)
"""

import json
import sys
import time
import httpx
from pathlib import Path
from typing import Optional

class ControlCenterDemo:
    def __init__(self, base_url: str = "http://127.0.0.1:8793"):
        self.client = httpx.Client(base_url=base_url, timeout=120)
        self.task_id: Optional[str] = None

    def create_autopilot_task(
        self,
        title: str,
        requirements: str,
        autopilot_level: str = "full",
        create_pr: bool = True,
        deploy: bool = True,
    ) -> dict:
        """Create autopilot task"""
        task_data = {
            "title": title,
            "requirements": requirements,
            "autopilot_level": autopilot_level,
            "create_pr": create_pr,
            "deploy": deploy,
            "timestamp": time.strftime("%Y%m%d-%H%M%S"),
        }

        print(f"📝 Creating task: {title}")
        response = self.client.post("/api/autopilot/tasks", json=task_data)
        response.raise_for_status()

        task = response.json()
        self.task_id = task["task_id"]
        print(f"✅ Task created: {self.task_id}")

        return task

    def watch_progress(self, timeout_secs: int = 1800):
        """Watch task progress"""
        if not self.task_id:
            raise ValueError("No task ID")

        print(f"\n🔍 Watching task progress (timeout: {timeout_secs}s)...")
        start = time.time()
        last_state = None

        while time.time() - start < timeout_secs:
            try:
                response = self.client.get(f"/api/autopilot/tasks/{self.task_id}")
                response.raise_for_status()
                status = response.json()

                state = (
                    status.get("phase"),
                    status.get("validation_passed"),
                    status.get("pr_created"),
                    len(status.get("decisions", [])),
                )

                if state != last_state:
                    phase = status.get("phase", "unknown")
                    print(f"[{time.strftime('%H:%M:%S')}] Phase: {phase}")

                    # Show decisions
                    for decision in status.get("decisions", []):
                        print(f"  🤖 Decision: {decision['point']} → {decision['action']}")
                        print(f"     Reason: {decision['reason']}")

                    # Show PR if created
                    if status.get("pr_url"):
                        print(f"  🔗 PR: {status['pr_url']}")

                    # Show deployment status
                    if status.get("deployment"):
                        for env_status in status["deployment"].get("environments", []):
                            env = env_status["environment"]
                            ready = "✅" if env_status["ready"] else "⏳"
                            print(f"  {ready} {env}: {env_status['pods_ready']}/{env_status['pods_total']} pods")

                    last_state = state

                # Check if complete
                if status.get("success") is not None:
                    if status["success"]:
                        print(f"\n🎉 Task completed successfully!")
                        print(f"   Execution time: {status.get('execution_time_secs', 0):.1f}s")
                        return status
                    else:
                        print(f"\n❌ Task failed: {status.get('error')}")
                        return status

            except httpx.HTTPError as e:
                print(f"⚠️  API error: {e}")

            time.sleep(5)

        print("\n⏰ Timeout waiting for task completion")
        return None

    def get_system_status(self):
        """Check system availability"""
        print("\n🔧 System Status:")
        try:
            response = self.client.get("/api/autopilot/status")
            response.raise_for_status()
            status = response.json()

            components = {
                "OpenHands + Codex": status.get("openhands", False),
                "GitHub Integration": status.get("github", False),
                "Kata Sandbox": status.get("kata", False),
                "OpenChoreo": status.get("openchoreo", False),
            }

            for name, available in components.items():
                icon = "✅" if available else "❌"
                print(f"  {icon} {name}")

            return status

        except httpx.HTTPError as e:
            print(f"⚠️  Failed to get system status: {e}")
            return None


def demo_simple_web_app():
    """Demo: Simple web application"""
    demo = ControlCenterDemo()

    # Check system status
    demo.get_system_status()

    # Create task
    task = demo.create_autopilot_task(
        title="Simple Web App",
        requirements="""
        Create a simple Python Flask web application:
        - Root endpoint '/' returns 'Hello from Vinzavod Control Center!'
        - '/health' endpoint returns JSON: {"status": "ok", "version": "1.0.0"}
        - '/api/info' endpoint returns JSON with current timestamp
        - Use only standard library except Flask
        - Include proper error handling
        """,
        autopilot_level="full",
        create_pr=True,
        deploy=True,
    )

    # Watch progress
    result = demo.watch_progress(timeout_secs=1800)

    if result and result.get("success"):
        print("\n📋 Summary:")
        print(f"  Files created: {len(result.get('files_created', []))}")
        print(f"  Validation: {'✅ Passed' if result.get('validation_passed') else '❌ Failed'}")
        print(f"  PR created: {'✅ Yes' if result.get('pr_created') else '❌ No'}")
        if result.get("pr_url"):
            print(f"  PR URL: {result['pr_url']}")

        return True

    return False


def demo_from_prompt_file(prompt_file: str, title: str = "Custom Task"):
    """Demo: Create task from prompt file"""
    demo = ControlCenterDemo()

    prompt_path = Path(prompt_file)
    if not prompt_path.exists():
        print(f"❌ Prompt file not found: {prompt_file}")
        return False

    requirements = prompt_path.read_text(encoding="utf-8").strip()

    demo.get_system_status()

    task = demo.create_autopilot_task(
        title=title,
        requirements=requirements,
        autopilot_level="full",
        create_pr=True,
        deploy=True,
    )

    result = demo.watch_progress(timeout_secs=1800)

    return result and result.get("success")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        # Custom task from prompt file
        prompt_file = sys.argv[1]
        title = sys.argv[2] if len(sys.argv) > 2 else "Custom Task"
        success = demo_from_prompt_file(prompt_file, title)
    else:
        # Default demo
        success = demo_simple_web_app()

    sys.exit(0 if success else 1)
