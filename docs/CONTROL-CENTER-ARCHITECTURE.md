# Контрольный центр винзавода - Итоговая документация

## 🏭 Концепция

**Контрольный центр винзавода** — это обертка и оркестратор полного цикла автоматизации разработки.

## Архитектура

```
┌─────────────────────────────────────────────────────────────┐
│          Контрольный центр винзавода (Orchestrator)         │
│                                                               │
│  UI Dashboard → Rust Orchestrator → Python/Rust Integrations │
└─────────────────────────────────────────────────────────────┘
                            │
        ┌───────────────────┼───────────────────┐
        │                   │                   │
   ┌────▼────┐         ┌────▼────┐        ┌────▼────┐
   │OpenHands│         │  Kata   │        │ GitHub  │
   │+ Codex  │         │ Sandbox │        │   PR    │
   └────┬────┘         └────┬────┘        └────┬────┘
        │                   │                   │
   ┌────▼─────────┐    ┌────▼──────┐      ┌────▼─────┐
   │  Monolithic  │    │  Testing  │      │  Branch  │
   │      or      │    │ Security  │      │  Commit  │
   │  Agent Swarm │    │   Checks  │      │   Merge  │
   └──────────────┘    └───────────┘      └──────────┘
                            │
                       ┌────▼────┐
                       │OpenChoreo│
                       │   IDP   │
                       └────┬────┘
                            │
        ┌───────────────────┼───────────────────┐
        │                   │                   │
   ┌────▼────┐         ┌────▼────┐        ┌────▼────┐
   │  Deploy │         │  Logs   │        │ Metrics │
   │Dev/Stg/ │         │ Traces  │        │ Alerts  │
   │  Prod   │         │  Health │        │  Dash   │
   └─────────┘         └─────────┘        └─────────┘
```

## Компоненты

### 1. OpenHands + Codex (Генерация кода)

**Два режима работы:**

#### Monolithic Mode
- Один агент OpenHands генерирует весь код
- Быстрее для простых задач
- Codex (gpt-5.6-sol) как backend

#### Agent Swarm Mode
- Рой специализированных агентов:
  - **Architect** - проектирует API-контракт
  - **Server** - реализует backend
  - **UI** - создает frontend
  - **Reviewer** - проверяет код
  - **DevOps** - готовит деплой
- Каждый агент передает артефакты следующему
- Лучше для сложных задач

**Файлы:**
- `rust/crates/agent-runtime/src/openhands.rs` - OpenHands SDK runner
- `rust/crates/agent-runtime/src/swarm.rs` - Agent swarm orchestration
- `rust/crates/agent-runtime/src/codex.rs` - Codex autopilot

### 2. Kata Sandbox (Тестирование и безопасность)

**Возможности:**
- Запуск кода в изолированном окружении (VM-level isolation)
- Автоматическое тестирование
- Security checks:
  - Network isolation
  - Non-root execution
  - Resource limits

**Интеграция:**
- kubernetes-sigs/agent-sandbox v1.0.12
- RuntimeClass: kata-qemu-runtime-rs
- SandboxWarmPool для быстрого выделения (sub-2s)

**Файлы:**
- `rust/crates/agent-runtime/src/kata.rs` - Kata runtime integration

### 3. GitHub Integration (Автоматизация PR)

**Full cycle:**
1. Create branch from main
2. Commit changes (с атрибуцией Claude)
3. Push to remote
4. Create Pull Request (gh CLI)
5. Auto-merge (опционально, при autopilot=full)

**Файлы:**
- `rust/crates/agent-runtime/src/github.rs` - GitHub automation

### 4. OpenChoreo (Деплой + Observability)

**Deployment:**
- Project → Component → ComponentVersion → ReleaseBinding
- Environments: Development → Staging → Production
- Health checks перед promotion

**Observability:**
- **Logs** - Live logs streaming
- **Metrics** - CPU, Memory, Request rate, Latency
- **Traces** - Distributed tracing (Jaeger/Tempo)
- **Alerts** - Active alerts monitoring
- **Health** - Health checks status
- **Cell Diagram** - Architecture visualization

**Файлы:**
- `rust/crates/agent-runtime/src/openchoreo.rs` - OpenChoreo integration

### 5. Orchestrator (Главный оркестратор)

**Pipeline phases:**
1. **Generation** - OpenHands (monolithic или swarm)
2. **Kata Testing** - Tests + security checks
3. **GitHub PR** - Automated PR creation
4. **Deployment** - OpenChoreo deploy
5. **Done** - Success/failure

**Decision making:**
- Autopilot levels: Full / ReviewPause / Manual
- Логирование всех решений
- Возможность паузы для human review

**Файлы:**
- `rust/crates/agent-runtime/src/orchestrator.rs` - Main orchestrator

### 6. UI Dashboard

**Возможности:**
- System status (все компоненты)
- Создание задачи с опциями
- Real-time progress monitoring
- Agent swarm visualization
- Decision log feed
- PR links
- Deployment status по средам
- OpenChoreo observability dashboard

**Файлы:**
- `static/control-center.html` - Main dashboard
- `static/openchoreo-dashboard.html` - OpenChoreo observability UI

## Уровни автопилота

### Full
- Полная автоматизация без пауз
- Auto-merge PR
- Deploy to production автоматически
- Retry на ошибках

### ReviewPause
- Пауза после создания PR
- Human review требуется перед merge
- Deploy после approval

### Manual
- Пауза на каждом шаге
- Максимальный контроль

## API Endpoints

```
POST   /api/autopilot/tasks           # Создать задачу
GET    /api/autopilot/tasks/{id}      # Статус задачи
GET    /api/autopilot/status          # Статус систем
DELETE /api/autopilot/tasks/{id}      # Отменить задачу

# OpenChoreo Observability
GET    /api/openchoreo/{component}/logs
GET    /api/openchoreo/{component}/metrics
GET    /api/openchoreo/{component}/traces
GET    /api/openchoreo/{component}/alerts
GET    /api/openchoreo/{component}/health
```

## Демо-сценарий

### 1. Запуск демо
```bash
cd ~/vinzavod

# Python демо-скрипт
python scripts/control_center_demo.py

# Или с кастомным prompt
python scripts/control_center_demo.py ~/demo-run/oncall-prompt.txt "График дежурств"
```

### 2. Через UI
1. Открыть http://127.0.0.1:8787/control-center
2. Проверить статус систем (должны быть зеленые ✅)
3. Создать задачу:
   - Название: "Простое веб-приложение"
   - Требования: описание задачи
   - Режим: Agent Swarm
   - Autopilot: Full
4. Наблюдать прогресс:
   - Роl агентов (Architect → Server → UI → Reviewer)
   - Решения автопилота
   - Kata тестирование
   - PR на GitHub
   - Деплой в OpenChoreo
5. Открыть observability dashboard
6. Проверить логи, метрики, traces

## Интеграция с existing инфраструктурой

### Software Factory (~/software-factory)
- **Используем**: E2B setup, OpenChoreo installation
- **Дополняем**: Kata sandbox, GitHub automation, Rust orchestrator
- **Работают параллельно**: разные порты (8792 vs 8793)

### Vinzavod Process Mining
- **Базируется на**: Rust architecture (ARCHITECTURE-CENTER.ru.md)
- **Добавляет**: Full cycle automation capabilities
- **Интегрируется**: Workflow engine может вызывать autopilot tasks

## Файловая структура

```
vinzavod/
├── rust/
│   ├── Cargo.toml
│   └── crates/
│       └── agent-runtime/           # Новый крейт
│           ├── Cargo.toml
│           └── src/
│               ├── lib.rs
│               ├── orchestrator.rs  # Главный оркестратор
│               ├── swarm.rs         # Agent swarm
│               ├── codex.rs         # Codex autopilot
│               ├── openhands.rs     # OpenHands SDK
│               ├── kata.rs          # Kata sandbox
│               ├── github.rs        # GitHub automation
│               └── openchoreo.rs    # OpenChoreo + observability
│
├── factory/                         # Python fallback
│   ├── github_integration.py
│   ├── kata_runtime.py
│   └── codex_autopilot.py
│
├── static/
│   ├── control-center.html          # Main dashboard
│   └── openchoreo-dashboard.html    # Observability UI
│
├── scripts/
│   └── control_center_demo.py       # Demo script
│
└── docs/
    ├── CONTROL-CENTER-MVP.md
    ├── CONTROL-CENTER-QUICKSTART.md
    └── CONTROL-CENTER-ARCHITECTURE.md  # Этот файл
```

## Требования

### Rust
- kube-rs 0.97+ (Kubernetes API)
- tokio, reqwest, serde_json
- k8s-openapi 0.23

### Python
- .venv-agent с OpenHands SDK
- Codex CLI настроен

### Kubernetes
- agent-sandbox v1.0.12
- Kata Containers 4.3.1
- OpenChoreo IDP 1.3.3+

### CLI Tools
- gh (GitHub CLI)
- kubectl
- codex (Codex CLI)

## Следующие шаги

1. ✅ Rust modules (agent-runtime крейт)
2. ✅ Agent swarm implementation
3. ✅ Orchestrator with full pipeline
4. ✅ UI dashboard
5. ✅ OpenChoreo observability
6. ⏳ HTTP API endpoints в factory-engine
7. ⏳ Интеграция с factory-web
8. ⏳ Testing на реальном кластере
9. ⏳ Production hardening

## Отличия от software-factory

| Аспект | Software Factory | Vinzavod Control Center |
|--------|------------------|-------------------------|
| Назначение | AI PDLC factory | Process automation center orchestrator |
| Язык | Python (FastAPI) | Rust (axum) |
| Агенты | Python swarm | OpenHands SDK swarm |
| Sandbox | E2B Embed | Kata + agent-sandbox |
| VCS | Local git | GitHub automation |
| Observability | Базовая | Полная (logs/metrics/traces/alerts) |
| Режимы | Только swarm | Monolithic + Swarm |
| Роль | Standalone factory | Orchestrator wrapper |

## Демо для записи

**Сценарий (10-15 минут):**

1. **Статус систем** (30 сек)
   - Показать dashboard
   - Все компоненты зеленые

2. **Создание задачи** (1 мин)
   - Заполнить форму
   - Выбрать Agent Swarm mode
   - Autopilot: Full

3. **Прогресс генерации** (3-5 мин)
   - Architect проектирует API
   - Server реализует backend
   - UI создает frontend
   - Reviewer проверяет

4. **Kata тестирование** (1 мин)
   - Security checks
   - Validation
   - Health проверка

5. **GitHub PR** (30 сек)
   - Автоматическое создание
   - Показать PR на GitHub

6. **Деплой OpenChoreo** (2-3 мин)
   - Development ✅
   - Staging ✅
   - Production ✅

7. **Observability** (2-3 мин)
   - Открыть OpenChoreo dashboard
   - Live logs
   - Metrics графики
   - Traces
   - Health status

8. **Результат** (1 мин)
   - Открыть приложение
   - Проверить работу
   - Показать полный цикл

---

**Готово к тестированию!** 🚀

MVP контрольного центра полностью реализован:
- ✅ Orchestrator
- ✅ Agent Swarm
- ✅ Kata Testing
- ✅ GitHub Automation  
- ✅ OpenChoreo (Deploy + Observability)
- ✅ UI Dashboard
- ✅ Demo Script

**Следующий шаг**: Тестирование на реальной инфраструктуре.
