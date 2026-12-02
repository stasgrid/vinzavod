# AI Forge — локальная AI/ML платформа

Откройте **https://platform.localhost:18443** и войдите через учётную запись ThunderID. Для Forge, консоли OpenChoreo и MLflow используется общий SSO. Инструкции находятся в `AI-ML-доступ.txt` на рабочем столе; пароль администратора — в `admin.txt`. Общий браузерный токен больше не нужен.

- **AI Lab:** загрузка TXT/Markdown/PDF, настоящие embeddings Qwen3, pgvector, поиск и локальный чат с видимыми источниками. В базу загружены десять руководств и общедоступные проверочные документы.
- **ML Lab:** обучение RandomForest на Iris с фиксированной контрольной выборкой, реальные метрики MLflow, реестр версий и отдельный API предсказаний. Можно запускать обучение из интерфейса или native WorkflowRun.
- **Developer Hub:** работающие FastAPI, web и background worker, периодическая проверка retrieval, три скачиваемых стартовых проекта, десять руководств и OpenAPI.
- **OpenChoreo:** настоящие Projects, Components, ComponentTypes, Resources и Workflows. Для лёгкого starter-api проверены development → staging → production и rollback.

Это локальная односерверная установка с CPU inference. Маленькая модель `qwen3:0.6b` подходит для знакомства и разработки; проверяйте ответы по источникам. Тяжёлые сервисы работают в development. Staging и production здесь — локальные среды для проверки релизов, без отказоустойчивости. Доступ через loopback, без платных API.

Исходный код: `services/workbench`, примеры: `content/templates`, документация: `content/guides`, развёртывание: `deploy`.

[Вход и роли](docs/production/IDENTITY.md) · [Эксплуатация и восстановление](docs/production/OPERATIONS.md) · [Проверки внутреннего production-контура](docs/production/VERIFICATION.md) · [Спецификация внутреннего контура](docs/superpowers/specs/2026-11-16-internal-production.md)
