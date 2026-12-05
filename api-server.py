#!/usr/bin/env python3
"""
Простой API сервер для демонстрации контрольного центра
Запускается вместо Rust версии если cargo недоступен
"""

from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime
import json
import uuid
import threading
import time

pipelines = {
    "task-001": {
        "task_id": "task-001",
        "title": "Auth Service Refactor",
        "phase": "testing",
        "execution_mode": "swarm",
        "progress": 65,
        "agents_online": 4,
        "success": None,
        "error": None,
        "logs": [
            {"timestamp": "10:35", "agent": "KATA", "message": "Tests passed: 24/24 successful", "level": "success"},
            {"timestamp": "10:34", "agent": "KATA", "message": "Security checks completed", "level": "success"},
            {"timestamp": "10:33", "agent": "UI", "message": "login.html created (89 lines)", "level": "info"},
            {"timestamp": "10:32", "agent": "SERVER", "message": "auth/middleware.py updated (67 lines)", "level": "info"},
            {"timestamp": "10:31", "agent": "SERVER", "message": "auth/jwt_handler.py created (142 lines)", "level": "info"},
            {"timestamp": "10:30", "agent": "ARCHITECT", "message": "API contract created", "level": "info"},
        ]
    },
    "task-002": {
        "task_id": "task-002",
        "title": "Payment Gateway",
        "phase": "pending",
        "execution_mode": "monolithic",
        "progress": 0,
        "agents_online": 4,
        "success": None,
        "error": None,
        "logs": []
    }
}

def simulate_pipeline(task_id):
    """Симулирует выполнение пайплайна"""
    phases = [
        ("pending", 0),
        ("generation", 25),
        ("testing", 50),
        ("review", 75),
        ("deployment", 90),
        ("done", 100),
    ]

    for phase, progress in phases:
        time.sleep(5)
        if task_id in pipelines:
            pipelines[task_id]["phase"] = phase
            pipelines[task_id]["progress"] = progress

            agent = {
                "generation": "ARCHITECT",
                "testing": "KATA",
                "review": "REVIEWER",
                "deployment": "OPENCHOREO",
            }.get(phase, "SYSTEM")

            pipelines[task_id]["logs"].append({
                "timestamp": datetime.now().strftime("%H:%M"),
                "agent": agent,
                "message": f"Phase {phase} started",
                "level": "info"
            })

            if phase == "done":
                pipelines[task_id]["success"] = True

class APIHandler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.end_headers()

    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()

        if self.path == '/api/health':
            response = {
                "status": "ok",
                "service": "vinzavod-control-center",
                "version": "1.0.0"
            }
        elif self.path == '/api/system/health':
            response = {
                "codex_connected": True,
                "openhands_running": True,
                "kata_ready": True,
                "github_connected": True,
                "openchoreo_available": True,
                "postgres_connected": True,
                "all_systems_operational": True
            }
        elif self.path == '/api/system/metrics':
            response = {
                "tasks_today": 12,
                "tasks_active": 3,
                "tasks_completed": 9,
                "success_rate": 92.0,
                "avg_completion_time_hours": 4.2,
                "cpu_usage_percent": 45.0,
                "memory_used_gb": 2.1,
                "memory_total_gb": 16.0
            }
        elif self.path == '/api/pipelines':
            response = list(pipelines.values())
        elif self.path.startswith('/api/tasks/'):
            task_id = self.path.split('/')[-1]
            if task_id in pipelines:
                response = pipelines[task_id]
            else:
                self.send_response(404)
                response = {"error": "Not found"}
        elif self.path.startswith('/api/pipelines/') and '/logs' in self.path:
            task_id = self.path.split('/')[-2]
            if task_id in pipelines:
                response = pipelines[task_id]["logs"]
            else:
                self.send_response(404)
                response = {"error": "Not found"}
        else:
            self.send_response(404)
            response = {"error": "Not found"}

        self.wfile.write(json.dumps(response).encode())

    def do_POST(self):
        if self.path == '/api/tasks':
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            data = json.loads(post_data.decode())

            task_id = f"task-{uuid.uuid4().hex[:8]}"

            pipelines[task_id] = {
                "task_id": task_id,
                "title": data.get("title", "New Task"),
                "phase": "pending",
                "execution_mode": data.get("execution_mode", "swarm"),
                "progress": 0,
                "agents_online": 4,
                "success": None,
                "error": None,
                "logs": [{
                    "timestamp": datetime.now().strftime("%H:%M"),
                    "agent": "SYSTEM",
                    "message": f"Task created: {data.get('title')}",
                    "level": "info"
                }]
            }

            # Запускаем симуляцию в фоне
            thread = threading.Thread(target=simulate_pipeline, args=(task_id,))
            thread.daemon = True
            thread.start()

            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()

            response = {
                "task_id": task_id,
                "status": "accepted",
                "message": "Task created and queued for execution"
            }
            self.wfile.write(json.dumps(response).encode())

    def log_message(self, format, *args):
        # Suppress default logging
        pass

if __name__ == '__main__':
    PORT = 8080
    server = HTTPServer(('127.0.0.1', PORT), APIHandler)
    print(f'🏭 Vinzavod Control Center API listening on http://127.0.0.1:{PORT}')
    print(f'📡 Ready to handle requests')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\n👋 Server stopped')
