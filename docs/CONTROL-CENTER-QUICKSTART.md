# Vinzavod Control Center - Quick Start

## Что это

Контрольный центр винзавода с полной автоматизацией:
- OpenHands + Codex → генерация кода
- Kata sandbox → безопасная валидация
- GitHub → автоматические PR
- OpenChoreo → деплой dev/staging/production

## Быстрый старт

### 1. Проверка зависимостей

```bash
# Rust (для сборки, если нужно)
rustc --version

# Python venv для OpenHands
ls -la .venv-agent/bin/python

# GitHub CLI
gh --version

# kubectl (для Kata)
kubectl version --client

# Codex CLI
codex --version
```

### 2. Настройка

```bash
# GitHub token (если нужны PR)
export GITHUB_TOKEN=ghp_your_token_here

# Codex CLI (если не в PATH)
export CODEX_CLI_PATH=/path/to/codex

# Kubeconfig (если не default)
export KUBECONFIG=~/.kube/config
```

### 3. Запуск демо

```bash
cd ~/vinzavod

# Простое веб-приложение (demo by default)
python scripts/control_center_demo.py

# Кастомная задача
python scripts/control_center_demo.py ~/demo-run/oncall-prompt.txt "График дежурств"
```

### 4. Мониторинг

Демо-скрипт показывает:
- ✅ Статус систем (OpenHands, GitHub, Kata, OpenChoreo)
- 📝 Создание задачи
- 🔍 Прогресс в реальном времени
- 🤖 Решения автопилота
- 🔗 Ссылку на PR
- 🚀 Статус деплоя по средам

## Пример вывода

```
🔧 System Status:
  ✅ OpenHands + Codex
  ✅ GitHub Integration
  ✅ Kata Sandbox
  ✅ OpenChoreo

📝 Creating task: Simple Web App
✅ Task created: task-20261205-220000

🔍 Watching task progress (timeout: 1800s)...
[22:00:15] Phase: generation
  🤖 Decision: validation_passed → proceed
     Reason: Validation passed successfully

[22:03:42] Phase: github
  🤖 Decision: create_pr → create_pr
     Reason: Creating PR for review
  🔗 PR: https://github.com/stasgrid/vinzavod/pull/123

[22:04:10] Phase: deployment
  ✅ development: 1/1 pods
  ✅ staging: 1/1 pods
  ✅ production: 1/1 pods

🎉 Task completed successfully!
   Execution time: 245.3s

📋 Summary:
  Files created: 2
  Validation: ✅ Passed
  PR created: ✅ Yes
  PR URL: https://github.com/stasgrid/vinzavod/pull/123
```

## Уровни автопилота

Измените в демо-скрипте `autopilot_level`:

```python
# Full - полная автоматизация
autopilot_level="full"

# Review pause - пауза после PR
autopilot_level="review_pause"

# Manual - ручной режим
autopilot_level="manual"
```

## API (когда будет готов)

```bash
# Статус систем
curl http://127.0.0.1:8793/api/autopilot/status | jq

# Создать задачу
curl -X POST http://127.0.0.1:8793/api/autopilot/tasks \
  -H "Content-Type: application/json" \
  -d '{
    "title": "Test App",
    "requirements": "Create a simple Flask app",
    "autopilot_level": "full",
    "create_pr": true,
    "deploy": true
  }'

# Статус задачи
curl http://127.0.0.1:8793/api/autopilot/tasks/task-123 | jq
```

## Troubleshooting

### OpenHands не найден
```bash
# Создать venv
uv venv --python 3.12 .venv-agent

# Установить зависимости
uv pip install --python .venv-agent/bin/python -r requirements-agent.txt
```

### GitHub CLI недоступен
```bash
# Fedora/RHEL
sudo dnf install gh

# Аутентификация
gh auth login
```

### Kata sandbox недоступен
```bash
# Проверить agent-sandbox
kubectl get sandboxtemplates -A

# Проверить RuntimeClass
kubectl get runtimeclass
```

### OpenChoreo недоступен
```bash
# Проверить кластер
kubectl cluster-info

# Проверить namespace
kubectl get projects -n default
```

## Следующие шаги

1. **UI Dashboard**: Откройте http://127.0.0.1:8787/control-center (после добавления)
2. **API**: Используйте HTTP API напрямую
3. **Интеграция**: Подключите к процессам винзавода

## Документация

- [MVP документация](CONTROL-CENTER-MVP.md)
- [Kata sandbox research](research/agent-sandbox-kata.md)
- [Архитектура центра](ARCHITECTURE-CENTER.ru.md)
