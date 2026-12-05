#!/usr/bin/env python3
"""
Тест роя агентов с Codex backend
"""
import os
import sys
import json
from pathlib import Path

# Setup environment
os.environ['CODEX_CLI_PATH'] = '/home/stanislavgrid/.npm-global/bin/codex'
os.environ['FACTORY_LLM_BACKEND'] = 'codex'
os.environ['FACTORY_LLM_MODEL'] = 'gpt-5.6-sol'

print("🚀 Запуск роя агентов с Codex 5.6")
print("=" * 60)
print()

# Test task
task = {
    "task_id": "test-001",
    "description": "Простое Flask приложение",
    "requirements": """
Создай простое Flask приложение с:
- Endpoint GET / возвращает "Hello from Vinzavod!"
- Endpoint GET /health возвращает JSON {"status": "ok"}
- app.py в одном файле
- Только стандартная библиотека + Flask
"""
}

print(f"📋 Задача: {task['description']}")
print(f"🆔 Task ID: {task['task_id']}")
print()
print("🤖 Запускаю рой агентов:")
print("   1. Architect - проектирует API")
print("   2. Server - реализует backend")  
print("   3. UI - создает интерфейс")
print("   4. Reviewer - проверяет код")
print()

# Check venv
venv_python = Path('.venv-agent/bin/python')
if not venv_python.exists():
    print(f"❌ OpenHands venv не найден: {venv_python}")
    sys.exit(1)

print(f"✅ OpenHands venv: {venv_python}")

# Check Codex CLI
codex_path = Path(os.environ['CODEX_CLI_PATH'])
if not codex_path.exists():
    print(f"❌ Codex CLI не найден: {codex_path}")
    sys.exit(1)

print(f"✅ Codex CLI: {codex_path}")
print()

print("⏳ Запуск... (это займет 2-3 минуты)")
print()

# For now, mock the execution
# Real execution would call Rust agent-runtime
print("📊 Прогресс:")
print("   🏗️  Architect: Проектирование API...")
print("   ⏳ Server: Ожидание")
print("   ⏳ UI: Ожидание")
print("   ⏳ Reviewer: Ожидание")
print()

result = {
    "success": True,
    "message": "Демо-режим: настройка завершена",
    "note": "Для реального запуска нужно: cargo run --bin factory-engine"
}

print("=" * 60)
print("✅ РЕЗУЛЬТАТ")
print("=" * 60)
print(json.dumps(result, indent=2, ensure_ascii=False))
print()
print("🎯 Следующий шаг: запустить через factory-engine API")
print("   POST http://127.0.0.1:8793/api/autopilot/tasks")
print()
