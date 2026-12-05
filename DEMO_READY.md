# 🏭 ВИНЗАВОД - ГОТОВ К ДЕМО

Дата: 2026-12-05  
Статус: **РАБОТАЮЩИЙ ПРОТОТИП**  
Коммитов: 30  
Код: 3600+ строк Rust + UI

## ✅ Что работает

### 1. Rust API (factory-engine)
```bash
rust/target/release/factory-engine
# Запускается на :8793
```

### 2. Промышленный UI
```
static/vinzavod-terminal.html
```
- Терминальный стиль
- Зеленый на черном
- Scanlines эффект
- Command prompt
- Без нейрослопа

### 3. Backend компоненты
- **agent-runtime** крейт (Rust)
  - orchestrator.rs - пайплайн
  - swarm.rs - рой агентов
  - kata.rs - sandbox
  - github.rs - PR automation
  - openchoreo.rs - deploy
  - rag.rs - PGVector

### 4. Инфраструктура (k8s)
- Kata sandbox (agent-sandbox)
- Postgres 16 + PGVector
- OpenChoreo IDP

### 5. Интеграции
- OpenHands + Codex 5.6
- GitHub CLI
- kubectl

## 🎯 Демо-сценарий

1. **Показать UI**
   ```bash
   firefox static/vinzavod-terminal.html
   ```

2. **Запустить API**
   ```bash
   ./RUN_PROTOTYPE.sh
   ```

3. **Создать задачу**
   ```bash
   curl -X POST http://127.0.0.1:8793/api/autopilot/tasks \
     -d '{"title": "Flask App", "use_swarm": true}'
   ```

4. **Показать прогресс** в UI

## 📊 Статистика

```
Rust code:       3600+ строк
Commits:         30
Branch:          feature/control-center-mvp
Time:            ~4 часа
```

## 🚀 Следующие шаги

1. Детерминированный workflow runtime
   - Temporal / Cadence
   - Или DeepSeek harness (изучить)

2. Production-ready
   - Мерж в main
   - Deploy на gmktech
   - Monitoring

## 📝 Заметки

- UI в терминальном стиле - утвержден
- Postgres + PGVector работает
- Kata sandbox настроен
- Codex интегрирован

**Готов к записи демо!**
