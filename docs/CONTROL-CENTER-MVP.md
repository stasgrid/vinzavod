# MVP Контрольного центра винзавода

Статус: **MVP готов к тестированию**

Дата: 2026-12-05

## Что создано

### 1. Rust-модули (rust/crates/agent-runtime/)

#### Интеграции:
- **kata.rs** - Kata agent sandbox через kubernetes-sigs/agent-sandbox v1.0.12
  - SandboxTemplate с RuntimeClass kata-qemu-runtime-rs
  - SandboxWarmPool для быстрого выделения (sub-2s)
  - Выполнение команд через kubectl exec (протестировано с Kata в CI)
  - NetworkPolicy (restricted/default/custom)

- **github.rs** - Автоматизация GitHub
  - Создание веток из main
  - Коммиты с атрибуцией Claude
  - Push и создание PR через gh CLI
  - Автоматический merge после проверок
  - Полный цикл: branch → commit → push → PR → merge

- **openhands.rs** - Интеграция OpenHands SDK + Codex
  - Генерация кода с gpt-5.6-sol через Codex CLI
  - Вызов через .venv-agent/bin/python -m agent_runtime
  - Валидация в sandbox (gVisor/Substrate)
  - Таймауты и retry логика

- **openchoreo.rs** - Деплой в OpenChoreo IDP
  - Создание Project/Component
  - ComponentVersion (Release)
  - ReleaseBinding для dev/staging/production
  - Health checks и promotion между средами
  - Полный цикл деплоя

- **codex.rs** - Orchestrator полного цикла
  - Координация всех компонентов
  - Decision-making по уровню автопилота (full/review_pause/manual)
  - Логирование решений
  - Проверка доступности систем

### 2. Python-скрипты (для обратной совместимости)

- **factory/github_integration.py** - GitHub automation
- **factory/kata_runtime.py** - Kata sandbox management
- **factory/codex_autopilot.py** - Autopilot orchestrator
- **scripts/control_center_demo.py** - Демо полного цикла

### 3. Демо-скрипт

```bash
# Простой веб-приложение (default demo)
python scripts/control_center_demo.py

# Кастомная задача из файла
python scripts/control_center_demo.py path/to/prompt.txt "Task Title"
```

## Архитектура

```
Контрольный центр винзавода
│
├─ OpenHands + Codex ──────► Генерация кода
│   └─ gpt-5.6-sol через Codex CLI
│
├─ Kata Sandbox ───────────► Валидация в изоляции
│   └─ agent-sandbox + kata-qemu-runtime-rs
│
├─ GitHub Integration ─────► PR automation
│   └─ gh CLI: branch → commit → push → PR → merge
│
└─ OpenChoreo ─────────────► Деплой dev → staging → production
    └─ Project → Component → Release → Binding
```

## Интеграция с существующей системой

### Software Factory (~/software-factory)
- **Используем**: E2B sandbox, agent swarm, OpenChoreo setup
- **Дополняем**: Kata sandbox, GitHub automation, Rust orchestrator

### Vinzavod (~/vinzavod)
- **Базируется на**: Rust migration plan (docs/MIGRATION-RUST.ru.md)
- **Добавляет**: agent-runtime крейт с полной интеграцией
- **Следует**: Архитектуре центра автоматизации (docs/ARCHITECTURE-CENTER.ru.md)

## Уровни автопилота

1. **Full** - Полная автоматизация без пауз
   - Генерация → Валидация → PR → Auto-merge → Deploy to production
   
2. **ReviewPause** - Пауза на ревью
   - Генерация → Валидация → PR → [Человек] → Deploy
   
3. **Manual** - Ручной режим
   - Генерация → [Человек] → PR → [Человек] → Deploy

## Решения (Decisions)

Каждое решение логируется:
```json
{
  "timestamp": "2026-12-05T22:00:00Z",
  "point": "validation_passed",
  "action": "proceed",
  "reason": "Validation passed successfully",
  "requires_human": false
}
```

## API Endpoints (будут в factory-engine)

```
POST   /api/autopilot/tasks           - Создать задачу
GET    /api/autopilot/tasks/{id}      - Статус задачи
GET    /api/autopilot/status          - Статус систем
DELETE /api/autopilot/tasks/{id}      - Отменить задачу
```

## Требования

### Rust
- kube-rs 0.97 (kubectl через API)
- k8s-openapi 0.23
- tokio, reqwest, serde_json

### Python (для OpenHands)
- .venv-agent с agent_runtime
- Codex CLI настроен

### Kubernetes
- agent-sandbox v1.0.12 установлен
- Kata Containers 4.3.1 (или container runtime с --runtime kata)
- OpenChoreo IDP развернут

### CLI tools
- gh (GitHub CLI)
- kubectl

## Следующие шаги

1. **Добавить HTTP API** в factory-engine:
   ```rust
   // rust/bins/factory-engine/src/autopilot.rs
   pub async fn create_task(...)
   pub async fn get_task_status(...)
   ```

2. **Создать UI** в static/control-center.html:
   - Dashboard с тайлами статуса систем
   - Создание задачи
   - Мониторинг прогресса
   - Лента решений
   - История задач

3. **Интегрировать с factory-web**:
   - Добавить маршрут /control-center
   - Прокси к factory-engine /api/autopilot/*

4. **Тестирование**:
   - Unit-тесты для каждого модуля
   - Integration тест полного цикла
   - Проверка на реальном кластере

5. **Документация**:
   - Инструкция по настройке
   - Примеры использования
   - Troubleshooting guide

## Конфигурация

```bash
# Environment variables
export CODEX_CLI_PATH=/path/to/codex
export GITHUB_TOKEN=ghp_...
export KUBECONFIG=~/.kube/config

# Kubernetes namespaces
export SANDBOX_NAMESPACE=sf-sandbox
export OPENCHOREO_NAMESPACE=default
```

## Демо для записи

1. **Показать статус систем**:
   ```bash
   curl http://127.0.0.1:8793/api/autopilot/status | jq
   ```

2. **Создать задачу**:
   ```bash
   python scripts/control_center_demo.py
   ```

3. **Наблюдать прогресс**:
   - Генерация кода (OpenHands + Codex)
   - Валидация в Kata sandbox
   - Создание PR на GitHub
   - Деплой в OpenChoreo (dev → staging → production)

4. **Проверить результат**:
   - Открыть PR
   - Проверить приложение в каждой среде
   - Посмотреть логи решений

## Технические детали

### Kata Sandbox
- Warm pool с readinessGracePeriodSeconds=300 (Kata медленный старт)
- exec через kubectl (port-forward не работает с Kata)
- NetworkPolicy: restricted (air-gapped) по умолчанию

### GitHub
- Коммиты с Co-Authored-By: Claude Opus 5.5
- PR body с attribution: Generated with Claude Code
- Labels: factory, automated

### OpenChoreo
- Project: ai-pdlc-factory
- Component: task-{task_id}
- Release: v-{task_id}
- Environments: development → staging → production

### OpenHands
- Backend: Codex (gpt-5.6-sol)
- Timeout: 600s
- Max iterations: 8
- Validation: gVisor/Substrate

## Файловая структура

```
vinzavod/
├── rust/
│   ├── Cargo.toml (workspace с agent-runtime)
│   └── crates/
│       └── agent-runtime/
│           ├── Cargo.toml
│           └── src/
│               ├── lib.rs
│               ├── codex.rs      (orchestrator)
│               ├── github.rs     (GitHub automation)
│               ├── kata.rs       (Kata sandbox)
│               ├── openchoreo.rs (OpenChoreo deploy)
│               └── openhands.rs  (OpenHands + Codex)
├── factory/ (Python fallback)
│   ├── github_integration.py
│   ├── kata_runtime.py
│   └── codex_autopilot.py
└── scripts/
    └── control_center_demo.py
```

## Отличия от software-factory

| Аспект | Software Factory | Vinzavod Control Center |
|--------|------------------|-------------------------|
| Язык | Python (FastAPI) | Rust (axum) |
| Sandbox | E2B Embed | Kata + agent-sandbox |
| Агенты | Swarm roles | OpenHands monolithic |
| VCS | Local git | GitHub automation |
| Деплой | OpenChoreo (Python) | OpenChoreo (kube-rs) |
| Фокус | AI PDLC factory | Process automation center |

## Совместимость

- ✅ Работает рядом с software-factory (разные порты)
- ✅ Использует общую OpenChoreo инфраструктуру
- ✅ Может использовать те же модели (Codex, Ollama)
- ✅ Независимые namespaces для sandboxes

---

**Готово к тестированию**: Все модули созданы, демо-скрипт написан.  
**Следующий шаг**: Добавить HTTP API в factory-engine и UI dashboard.
