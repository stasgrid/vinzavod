# Быстрый тест MVP контрольного центра

## Проверка зависимостей

```bash
# 1. Python venv для OpenHands
ls -la .venv-agent/bin/python

# 2. GitHub CLI
gh --version

# 3. kubectl (для Kata)
kubectl version --client

# 4. Codex CLI (опционально)
codex --version || echo "Codex CLI не установлен (можно использовать Ollama)"
```

## Запуск демо

```bash
cd ~/vinzavod

# Простой тест (без реальных компонентов - mock mode)
python scripts/control_center_demo.py
```

## Просмотр UI

```bash
# Открыть в браузере (когда factory-engine будет запущен)
# http://127.0.0.1:8787/control-center
# http://127.0.0.1:8787/openchoreo-dashboard
```

## Статус

✅ Код написан и закоммичен  
⏳ HTTP API endpoints (нужно добавить в factory-engine)  
⏳ Интеграция с factory-web  
⏳ Тестирование на реальной инфраструктуре  

## Следующие шаги

1. Добавить HTTP API в `rust/bins/factory-engine/src/autopilot.rs`
2. Добавить маршруты в `factory-web` для `/control-center`
3. Протестировать на реальном кластере с OpenChoreo
4. Записать демо полного цикла

## Ветка

```bash
git branch  # feature/control-center-mvp
git log --oneline -5  # 4 коммита с MVP
```
