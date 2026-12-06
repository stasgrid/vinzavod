"""
Kata Agent Sandbox Runtime Integration for Vinzavod Control Center

Based on agent-sandbox v1.0.12 + Kata Containers 4.3.1
Implements SandboxClaim lifecycle with Kata isolation
"""

import os
import json
import subprocess
import time
from pathlib import Path
from typing import Optional, Dict, Any, List, Union
from dataclasses import dataclass
from datetime import datetime, timedelta

# The original standalone CLI also runs directly as python factory/kata_runtime.py.
if __package__:
    from factory.kata_claims import KataError, RUNTIME, configured, readiness, role_session, validate


@dataclass
class SandboxConfig:
    """Configuration for Kata sandbox"""
    name: str
    namespace: str = "default"
    runtime_class: str = "kata-qemu-runtime-rs"
    image: str = "python:3.12-alpine"
    warm_pool: Optional[str] = None
    ttl_seconds: int = 3600
    cpu_limit: str = "1000m"
    memory_limit: str = "2Gi"
    network_policy: str = "restricted"  # restricted, default, custom


@dataclass
class SandboxStatus:
    """Status of sandbox"""
    ready: bool
    phase: str
    pod_ips: List[str]
    service_fqdn: Optional[str]
    conditions: Dict[str, Any]
    sandbox_name: str
    error: Optional[str] = None


class KataAgentSandbox:
    """
    Kata-based agent sandbox using kubernetes-sigs/agent-sandbox

    Uses SandboxClaim + SandboxWarmPool for fast allocation
    Executes commands via kubectl exec (tested with Kata in CI)
    """

    def __init__(
        self,
        namespace: str = "sf-sandbox",
        kubeconfig: Optional[str] = None
    ):
        self.namespace = namespace
        self.kubeconfig = kubeconfig or os.getenv("KUBECONFIG")
        self.kubectl_available = self._check_kubectl()

    def _check_kubectl(self) -> bool:
        """Check if kubectl is available"""
        try:
            result = subprocess.run(
                ["kubectl", "version", "--client=true", "--output=json"],
                capture_output=True,
                timeout=5
            )
            return result.returncode == 0
        except (subprocess.SubprocessError, FileNotFoundError):
            return False

    def _kubectl(self, args: List[str], input_data: Optional[str] = None) -> Dict[str, Any]:
        """Execute kubectl command"""
        cmd = ["kubectl"]

        if self.kubeconfig:
            cmd.extend(["--kubeconfig", self.kubeconfig])

        cmd.extend(args)

        try:
            result = subprocess.run(
                cmd,
                input=input_data,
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
            return {"success": False, "error": "kubectl timeout"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def create_warm_pool(
        self,
        pool_name: str,
        template_name: str,
        replicas: int = 2,
        readiness_grace_period: int = 300
    ) -> Dict[str, Any]:
        """
        Create SandboxWarmPool for fast allocation

        Kata needs longer readiness grace period (300s recommended)
        """
        manifest = {
            "apiVersion": "extensions.agents.x-k8s.io/v1beta1",
            "kind": "SandboxWarmPool",
            "metadata": {
                "name": pool_name,
                "namespace": self.namespace
            },
            "spec": {
                "replicas": replicas,
                "sandboxTemplateRef": {
                    "name": template_name
                },
                "readinessGracePeriodSeconds": readiness_grace_period,
                "updateStrategy": {
                    "type": "OnReplenish"
                }
            }
        }

        result = self._kubectl(
            ["apply", "-f", "-"],
            input_data=json.dumps(manifest)
        )

        return {
            "success": result["success"],
            "pool_name": pool_name,
            "template": template_name,
            "replicas": replicas,
            "message": f"Warm pool {pool_name} created" if result["success"] else "Failed to create warm pool"
        }

    def create_sandbox_template(
        self,
        template_name: str,
        config: SandboxConfig
    ) -> Dict[str, Any]:
        """
        Create SandboxTemplate with Kata runtime and secure NetworkPolicy
        """
        # Network policy based on security level
        network_policy = None
        if config.network_policy == "restricted":
            # Air-gapped: no egress at all
            network_policy = {
                "ingress": [],
                "egress": []
            }
        elif config.network_policy == "default":
            # Agent-sandbox secure default (internet only, no cluster)
            network_policy = None  # Let controller create default

        manifest = {
            "apiVersion": "extensions.agents.x-k8s.io/v1beta1",
            "kind": "SandboxTemplate",
            "metadata": {
                "name": template_name,
                "namespace": self.namespace
            },
            "spec": {
                "podTemplate": {
                    "spec": {
                        "runtimeClassName": config.runtime_class,
                        "containers": [{
                            "name": "sandbox",
                            "image": config.image,
                            "command": ["/bin/sh", "-c", "tail -f /dev/null"],
                            "resources": {
                                "limits": {
                                    "cpu": config.cpu_limit,
                                    "memory": config.memory_limit
                                }
                            },
                            "ports": [{
                                "containerPort": 8080,
                                "name": "http",
                                "protocol": "TCP"
                            }]
                        }],
                        "automountServiceAccountToken": False
                    }
                },
                "service": True,
                "failedPodPolicy": "Recreate",
                "networkPolicyManagement": "Managed"
            }
        }

        if network_policy:
            manifest["spec"]["networkPolicy"] = network_policy

        result = self._kubectl(
            ["apply", "-f", "-"],
            input_data=json.dumps(manifest)
        )

        return {
            "success": result["success"],
            "template_name": template_name,
            "runtime_class": config.runtime_class,
            "message": f"Template {template_name} created" if result["success"] else "Failed to create template"
        }

    def create_sandbox_claim(
        self,
        claim_name: str,
        warm_pool: str,
        ttl_seconds: int = 3600
    ) -> Dict[str, Any]:
        """
        Create SandboxClaim to allocate sandbox from warm pool

        Warm pool provides sub-2s allocation vs 10-30s cold start
        """
        manifest = {
            "apiVersion": "extensions.agents.x-k8s.io/v1beta1",
            "kind": "SandboxClaim",
            "metadata": {
                "name": claim_name,
                "namespace": self.namespace
            },
            "spec": {
                "warmPoolRef": {
                    "name": warm_pool
                },
                "lifecycle": {
                    "ttlSecondsAfterFinished": ttl_seconds,
                    "shutdownPolicy": "Delete"
                }
            }
        }

        result = self._kubectl(
            ["apply", "-f", "-"],
            input_data=json.dumps(manifest)
        )

        if not result["success"]:
            return {
                "success": False,
                "error": result["stderr"],
                "message": "Failed to create sandbox claim"
            }

        # Wait for Ready condition
        status = self.wait_for_ready(claim_name, timeout=120)

        return {
            "success": status.ready,
            "claim_name": claim_name,
            "sandbox_name": status.sandbox_name,
            "pod_ips": status.pod_ips,
            "service_fqdn": status.service_fqdn,
            "ready": status.ready,
            "message": f"Sandbox {status.sandbox_name} ready" if status.ready else f"Sandbox not ready: {status.error}"
        }

    def wait_for_ready(
        self,
        claim_name: str,
        timeout: int = 120
    ) -> SandboxStatus:
        """
        Wait for SandboxClaim to become ready

        kubectl wait --for=condition=Ready sandboxclaim/<name>
        """
        result = self._kubectl([
            "wait",
            f"sandboxclaim/{claim_name}",
            f"--for=condition=Ready",
            f"--timeout={timeout}s",
            f"--namespace={self.namespace}"
        ])

        if not result["success"]:
            return SandboxStatus(
                ready=False,
                phase="Waiting",
                pod_ips=[],
                service_fqdn=None,
                conditions={},
                sandbox_name="",
                error=result["stderr"]
            )

        # Get claim status to find actual sandbox name
        status_result = self._kubectl([
            "get", f"sandboxclaim/{claim_name}",
            "-o", "json",
            f"--namespace={self.namespace}"
        ])

        if not status_result["success"]:
            return SandboxStatus(
                ready=True,
                phase="Ready",
                pod_ips=[],
                service_fqdn=None,
                conditions={},
                sandbox_name=claim_name,  # Fallback
                error=None
            )

        claim_data = json.loads(status_result["stdout"])
        status_data = claim_data.get("status", {})
        sandbox_data = status_data.get("sandbox", {})

        return SandboxStatus(
            ready=True,
            phase="Ready",
            pod_ips=sandbox_data.get("podIPs", []),
            service_fqdn=sandbox_data.get("serviceFQDN"),
            conditions=status_data.get("conditions", []),
            sandbox_name=sandbox_data.get("name", claim_name),
            error=None
        )

    def exec_command(
        self,
        sandbox_name: str,
        command: List[str],
        timeout: int = 30
    ) -> Dict[str, Any]:
        """
        Execute command in sandbox using kubectl exec

        Uses standard pods/exec API (tested with Kata in CI)
        Note: Sandbox name may differ from claim name when using warm pool
        """
        # kubectl exec uses the pod name, which is the sandbox name
        result = self._kubectl([
            "exec",
            sandbox_name,
            f"--namespace={self.namespace}",
            "--",
            *command
        ])

        return {
            "success": result["success"],
            "stdout": result["stdout"],
            "stderr": result["stderr"],
            "exit_code": result["returncode"],
            "command": " ".join(command)
        }

    def copy_to_sandbox(
        self,
        sandbox_name: str,
        local_path: str,
        remote_path: str
    ) -> Dict[str, Any]:
        """
        Copy file to sandbox using kubectl cp

        Requires tar in the container image
        """
        result = self._kubectl([
            "cp",
            local_path,
            f"{self.namespace}/{sandbox_name}:{remote_path}"
        ])

        return {
            "success": result["success"],
            "local_path": local_path,
            "remote_path": remote_path,
            "message": f"Copied to {remote_path}" if result["success"] else "Copy failed"
        }

    def copy_from_sandbox(
        self,
        sandbox_name: str,
        remote_path: str,
        local_path: str
    ) -> Dict[str, Any]:
        """Copy file from sandbox"""
        result = self._kubectl([
            "cp",
            f"{self.namespace}/{sandbox_name}:{remote_path}",
            local_path
        ])

        return {
            "success": result["success"],
            "remote_path": remote_path,
            "local_path": local_path,
            "message": f"Copied from {remote_path}" if result["success"] else "Copy failed"
        }

    def delete_sandbox_claim(self, claim_name: str) -> Dict[str, Any]:
        """Delete sandbox claim (and associated sandbox)"""
        result = self._kubectl([
            "delete", f"sandboxclaim/{claim_name}",
            f"--namespace={self.namespace}"
        ])

        return {
            "success": result["success"],
            "claim_name": claim_name,
            "message": f"Sandbox claim {claim_name} deleted" if result["success"] else "Failed to delete"
        }

    def get_sandbox_logs(
        self,
        sandbox_name: str,
        tail: int = 100
    ) -> Dict[str, Any]:
        """Get logs from sandbox"""
        result = self._kubectl([
            "logs",
            sandbox_name,
            f"--namespace={self.namespace}",
            f"--tail={tail}"
        ])

        return {
            "success": result["success"],
            "logs": result["stdout"],
            "sandbox_name": sandbox_name
        }

    def full_cycle_test(self, test_id: str) -> Dict[str, Any]:
        """
        Complete test cycle:
        1. Create template
        2. Create warm pool
        3. Create claim
        4. Execute command
        5. Cleanup
        """
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        template_name = f"test-template-{timestamp}"
        pool_name = f"test-pool-{timestamp}"
        claim_name = f"test-claim-{test_id}"

        results = {
            "test_id": test_id,
            "timestamp": timestamp,
            "steps": {}
        }

        # Step 1: Create template
        config = SandboxConfig(
            name=template_name,
            namespace=self.namespace,
            runtime_class="kata-qemu-runtime-rs",
            network_policy="restricted"
        )

        template_result = self.create_sandbox_template(template_name, config)
        results["steps"]["template"] = template_result

        if not template_result["success"]:
            return {"success": False, "error": "Failed at template creation", "results": results}

        # Step 2: Create warm pool
        time.sleep(2)  # Let template settle
        pool_result = self.create_warm_pool(pool_name, template_name, replicas=1)
        results["steps"]["warm_pool"] = pool_result

        if not pool_result["success"]:
            return {"success": False, "error": "Failed at warm pool creation", "results": results}

        # Wait for warm pool to have ready replicas
        time.sleep(10)

        # Step 3: Create claim
        claim_result = self.create_sandbox_claim(claim_name, pool_name, ttl_seconds=600)
        results["steps"]["claim"] = claim_result

        if not claim_result["success"]:
            return {"success": False, "error": "Failed at claim creation", "results": results}

        sandbox_name = claim_result["sandbox_name"]

        # Step 4: Execute test command
        exec_result = self.exec_command(
            sandbox_name,
            ["echo", "Hello from Kata sandbox!"]
        )
        results["steps"]["exec"] = exec_result

        # Step 5: Cleanup
        time.sleep(2)
        cleanup_result = self.delete_sandbox_claim(claim_name)
        results["steps"]["cleanup"] = cleanup_result

        return {
            "success": exec_result["success"],
            "sandbox_name": sandbox_name,
            "output": exec_result["stdout"],
            "results": results
        }


def test_kata_runtime():
    """Test Kata runtime integration"""
    kata = KataAgentSandbox(namespace="sf-sandbox")

    print(f"kubectl available: {kata.kubectl_available}")

    if not kata.kubectl_available:
        print("kubectl not found. Install kubectl to use Kata sandbox integration.")
        return

    # Run full cycle test
    test_result = kata.full_cycle_test("demo-001")
    print(json.dumps(test_result, indent=2))

    return kata


if __name__ == "__main__":
    test_kata_runtime()
