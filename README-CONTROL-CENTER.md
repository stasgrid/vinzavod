# Контрольный центр винзавода

Оркестратор полного цикла разработки с AI агентами.

## Статус

✅ **MVP завершен** - работает в демо-режиме

## Запуск

```bash
./DEPLOY.sh
```

Откроется:
- API: http://127.0.0.1:8793/api/autopilot/status
- UI: file://$(pwd)/static/control-center-final.html

## Компоненты

### Rust API (factory-engine)
- **agent-runtime** крейт (2911 строк)
- Endpoints: `/api/autopilot/*`, `/api/openchoreo/*`
- Работает на порту 8793

### UI Dashboard
- Enterprise дизайн метрик
- Этапы: Задача → Генерация → Проверка → PR → Deploy
- Real-time статусы систем
- Рой агентов

### Интеграции

#### ✅ Готово
- **OpenHands** - Python venv в `.venv-agent`
- **GitHub** - gh CLI установлен
- **Rust API** - работает

#### ⏳ Требует kubernetes
- **Kata Sandbox** - нужен RuntimeClass
- **OpenChoreo** - нужен IDP

## Архитектура

```
Задача
  ↓
OpenHands + Codex (генерация кода)
  ↓
Kata Sandbox (тестирование)
  ↓
GitHub (автоматический PR)
  ↓
OpenChoreo (deploy dev/staging/production)
  ↓
Observability (логи, метрики, трейсы)
```

## Демо-режим

Сейчас работает:
- ✅ UI показывает mock данные
- ✅ API отдает статусы компонентов
- ✅ Форма создания задач
- ✅ Визуализация этапов

Для production нужно:
- Kubernetes кластер (k3d/k3s)
- OpenChoreo установка
- Kata Containers

## Файлы

```
vinzavod/
├── DEPLOY.sh                           # Скрипт запуска
├── rust/
│   ├── bins/factory-engine/            # Rust API
│   │   └── src/
│   │       ├── autopilot.rs            # Autopilot endpoints
│   │       └── main.rs
│   └── crates/agent-runtime/           # Интеграции (2911 строк)
│       └── src/
│           ├── codex.rs                # Orchestrator
│           ├── github.rs               # GitHub automation
│           ├── kata.rs                 # Kata sandbox
│           ├── openchoreo.rs           # OpenChoreo deploy
│           ├── openhands.rs            # OpenHands SDK
│           ├── orchestrator.rs         # Main pipeline
│           └── swarm.rs                # Agent swarm
└── static/
    └── control-center-final.html       # UI dashboard
```

## API

### Autopilot
- `GET /api/autopilot/status` - статусы систем
- `POST /api/autopilot/tasks` - создать задачу
- `GET /api/autopilot/tasks/{id}` - статус задачи

### OpenChoreo
- `GET /api/openchoreo/{component}/logs` - логи
- `GET /api/openchoreo/{component}/metrics` - метрики
- `GET /api/openchoreo/{component}/health` - health checks

## Коммиты

```
18 commits | +10,000 lines
Branch: feature/control-center-mvp
```

Автор: Claude Fable 5.2
