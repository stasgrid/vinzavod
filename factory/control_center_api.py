"""
Control Center API для винзавода
Быстрый Python wrapper для демонстрации MVP
"""

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing import Optional, List
import uvicorn
import os
from pathlib import Path

app = FastAPI(title="Vinzavod Control Center API")

# Serve static files
static_path = Path(__file__).parent.parent / "static"

@app.get("/")
async def root():
    return {"message": "Vinzavod Control Center API", "status": "running"}

@app.get("/control-center", response_class=HTMLResponse)
async def control_center():
    """Serve control center dashboard"""
    html_path = static_path / "control-center.html"
    return FileResponse(html_path)

@app.get("/openchoreo-dashboard", response_class=HTMLResponse)
async def openchoreo_dashboard():
    """Serve OpenChoreo observability dashboard"""
    html_path = static_path / "openchoreo-dashboard.html"
    return FileResponse(html_path)

# API Models
class TaskInput(BaseModel):
    title: str
    requirements: str
    autopilot_level: str = "full"
    use_swarm: bool = True
    create_pr: bool = True
    deploy: bool = True

class SystemStatus(BaseModel):
    openhands: bool
    swarm: bool
    kata: bool
    github: bool
    openchoreo: bool

class TaskStatus(BaseModel):
    task_id: str
    phase: str
    success: Optional[bool]
    swarm_context: Optional[dict]
    decisions: List[dict]
    pr_url: Optional[str]
    deployment: Optional[dict]

# API Endpoints
@app.get("/api/autopilot/status")
async def get_system_status():
    """Get system availability status"""
    # Check actual availability
    openhands_available = (Path.home() / ".venv-agent" / "bin" / "python").exists()

    return SystemStatus(
        openhands=openhands_available,
        swarm=openhands_available,  # Same requirement
        kata=False,  # Requires kubernetes
        github=os.system("gh --version >/dev/null 2>&1") == 0,
        openchoreo=False,  # Requires kubernetes
    )

@app.post("/api/autopilot/tasks")
async def create_task(task: TaskInput):
    """Create new autopilot task"""
    import time

    task_id = f"task-{int(time.time())}"

    # Start task execution in background
    # For demo, return immediately

    return {
        "success": True,
        "task_id": task_id,
        "message": "Task created and started",
        "mode": "swarm" if task.use_swarm else "monolithic"
    }

@app.get("/api/autopilot/tasks/{task_id}")
async def get_task_status(task_id: str):
    """Get task status"""
    # Mock status for demo
    return TaskStatus(
        task_id=task_id,
        phase="generation",
        success=None,
        swarm_context={
            "agents": [
                {
                    "role": "architect",
                    "status": "done",
                    "files": ["api_contract.json"]
                },
                {
                    "role": "server",
                    "status": "running",
                    "files": []
                },
                {
                    "role": "ui",
                    "status": "running",
                    "files": []
                }
            ]
        },
        decisions=[
            {
                "timestamp": "2026-12-05T22:30:00Z",
                "point": "generation",
                "action": "proceed",
                "reason": "Architect completed API contract",
                "requires_human": False
            }
        ],
        pr_url=None,
        deployment=None
    )

@app.get("/api/openchoreo/{component}/logs")
async def get_component_logs(component: str, env: str = "development"):
    """Get component logs"""
    return {
        "component": component,
        "environment": env,
        "logs": [
            {
                "timestamp": "2026-12-05T22:30:00Z",
                "level": "info",
                "message": "Application started",
                "source": component
            }
        ]
    }

@app.get("/api/openchoreo/{component}/metrics")
async def get_component_metrics(component: str, env: str = "development"):
    """Get component metrics"""
    return {
        "component": component,
        "environment": env,
        "cpu_usage_percent": 25.5,
        "memory_usage_mb": 128.0,
        "request_rate_per_sec": 10.2,
        "error_rate_percent": 0.1,
        "p95_latency_ms": 45.0
    }

@app.get("/api/openchoreo/{component}/health")
async def get_component_health(component: str, env: str = "development"):
    """Get component health"""
    return {
        "healthy": True,
        "checks": [
            {"name": "http", "status": "passing", "message": "HTTP responding"},
            {"name": "database", "status": "passing", "message": "DB connected"}
        ]
    }

if __name__ == "__main__":
    print("🏭 Starting Vinzavod Control Center API...")
    print("📊 Dashboard: http://127.0.0.1:8793/control-center")
    print("📈 OpenChoreo: http://127.0.0.1:8793/openchoreo-dashboard")
    print("🔧 API Docs: http://127.0.0.1:8793/docs")

    uvicorn.run(app, host="127.0.0.1", port=8793, log_level="info")
