> Архивная проверка первоначального профиля от15ноября. [Текущая проверка внутреннего HTTPS/SSO-контура](production/VERIFICATION.md).

# Проверка установленной платформы

Проверено 15 ноября 2026 на этой машине. Источник правды — выполненные HTTP/CLI проверки, Kubernetes status и реальные модели; интерфейс не содержит выдуманных метрик. Исходные локальные свидетельства без credentials: `generated/live-smoke.json`, `promotion.json`, `browser-evidence.json`, `recovery.json`, `restore-check.json`, `metrics.json`, `inventory.json`, `final-health.json`, `log-ingestion.json`. Они не коммитятся, чтобы пользовательские документы и будущие результаты не попадали в git.

| Проверка | Фактический результат |
|---|---|
| HTTP/CLI приложение + static + manifests | 26 passed,54.59s; после сохранения sample ещё2smoke-теста passed1.09s; 3 существующих deprecation warnings |
| AI Lab | 13 документов,34 chunks; настоящие 1024-мерные embeddings Qwen3 в pgvector |
| RAG | Векторный поиск находит документы; локальный Qwen3 отвечает с FORGE-7319 и цитатами на тестовый вопрос об Орионе |
| Обучение | Два native WorkflowRun + UI async job, зарегистрированы версии1–3; дополнительные проверки дали версии4–6; последний native WorkflowRun выполнен на финальном digest |
| Native final workflow | `ml-iris-final-e2640b8`: WorkflowSucceeded; image digest совпадает с финальным приложением |
| Prediction | Отдельный авторизованный model-serving API: setosa, probabilities=[1,0,0] для [5.1,3.5,1.4,0.2] |
| Developer catalog | ai-lab, ml-lab, developer-hub; 9 ProjectReleaseBindings, реальные runtime Components и retained Resources |
| Promotion | starter-api v1→staging; v2→development/staging; rollback staging→v1; повторно v2→staging/production; HTTP /version проверен на каждом шаге |
| Worker/CronJob | overview_checked содержит реальные counts/services; retrieval-quality-verified Complete, passed=true |
| Chromium UI | Вход, очистка токена, нет токена в browser storage, настоящий чат/источники, prediction, navigation, session restore/logout; 1440px и390px без горизонтального overflow; нет uncaught JS errors |
| Logs | OpenSearch container-logs:696 записей, совпавших с workbench/knowledge-monitor; worker не пишет секреты |
| Review | AI Hero Standards/Spec:3P2устранены, scoped re-review PASS; подробности [REVIEW.md](REVIEW.md) |
| Monitoring | workbench и model-serving Prometheus targets up; ServiceMonitor30s; operator0 restarts после исправления |
| Persistence | Последовательное пересоздание pod workbench/PostgreSQL/Ollama/MLflow/model-serving: те же12 документов/33вектора/3запуска; модели на PVC, версия3 предсказывает после рестартов |
| Backup restore | Все3дампа восстановлены в отдельный PostgreSQL без host ports: 3/71/12 public tables; 13 документов,34вектора,6model versions; artifact archive читается |
| Existing regression | Старый admin пароль отвергнут; приватный admin прошёл реальный OAuth authorization-code flow и API; greeting-service «Hello, Stranger!», React200 |
| Storage/controllers | 14 PVC Bound; 12 активных application pods Ready, контроллеры Ready; Helm releases deployed |
| Resource headroom | k3d Docker node около8GiB из16GiB, host Available около13GiB; это снимок после нагрузки, не benchmark |

Сбой `ml-iris-verified-release` произошёл во время намеренного восстановления сервисов; сохранён как история проверки. Повтор `ml-iris-release-verified-2` после готовности зависимостей успешен. Во время обслуживания не запускайте новые training jobs. Отсутствие git в slim образе даёт предупреждение MLflow о недоступном Git SHA; образ промаркирован source revision, а проверенный digest записан ниже.

## Зафиксированные образы и модели

- Workbench/MLflow/model-serving/final training image: `host.k3d.internal:10082/ai-platform/workbench@sha256:857d2ea342d2184dccc2c71d63ceb81a29a310c14c1dd0d21a82f81a564127d6`, финальные исходники `e2640b8` (UI `977b0b7`).
- Ollama0.40.16: `sha256:910d0d8107b538fb0894e63163eb195de0cc7aefcbc666dc62d3b18f71124592`.
- pgvector0.8.7/PG16: `sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f`.
- qwen3:0.6b: `7df6b6e09427a769808717c0a93cadc4ae99ed4eb8bf5ca557c90846becea435`.
- qwen3-embedding:0.6b: `ac6da0dfba84a81fdbfbaf330198c33cd77c4cdfc53e8bc50eb581914a15621d`.

Исходные внешние образы в renderer указаны версионными tags, фактически загруженные digest перечислены здесь; для воспроизведения используйте digest и проверяйте новые загрузки. Все8текущих application pods и CronJob новой платформы используют финальный application digest; отдельно Ollama/pgvector используют свои образы. Starter-api закреплён во всех трёх средах. Исторический bootstrap/v2 образ сохранён в истории promotion/rollback; текущие релизы обновлены. Модели и эксперименты настоящие; логирование Git SHA не требуется для выполнения.

## Изоляция и ограничения

Gateway привязан к loopback/приватной Docker сети; БД и Ollama не имеют внешних endpoints. Новые приложения работают без root, host Docker socket и service-account token; privileges/capabilities сброшены. Пароли случайные, отдельные роли workbench/mlflow без SUPERUSER, MLflow training identity ограничена одним experiment/model. PDF extraction изолирована в ограниченном subprocess; есть проверки входных размеров/чисел/auth/CSRF/concurrency. Секреты идут через OpenBao/ESO; private-файлы0700/0600. Политики Kubernetes additive; разрешены ровно необходимые сетевые пути, включая authenticated workflow и Prometheus.

Скриншоты реального браузера: [обзор](screenshots/overview.png), [AI Lab](screenshots/ai-lab.png), [ML Lab](screenshots/ml-lab.png), [Developer Hub](screenshots/developer-hub.png), [телефон](screenshots/mobile.png).

Установка односерверная и локальная, CPU-only. Нет гарантии HA, SLA, GPU или качества большой LLM. Тяжёлые зависимости находятся в development; локальные staging/production проверяют lifecycle лёгкого приложения. Резервная копия пока на том же диске, OpenBao после старта требует ручного unseal. Полные данные PostgreSQL не зашифрованы платформой на диске. Перед внешним использованием нужны отдельный production design, TLS, пользователи/SSO workbench и внешние backup. Нынешний workbench token общий локальный доступ и не заменяет multi-tenant IAM.

## Повторение тестов

```bash
cd ~/openchoreo/platform
PYTHONPATH=services/workbench /tmp/workbench-venv/bin/python -m pytest services/workbench/tests tests -q
node --check services/workbench/static/app.js
python -m compileall -q deploy
python ~/openchoreo/verify-login.py
```

Для независимой машины создайте Python3.12 venv, установите requirements приложения и pytest/httpx; тесты сами поднимают отдельный pgvector Docker container и временный MLflow. Только HTTP Ollama заменён контролируемым double в быстрых тестах; финальный live smoke использовал настоящую генерацию/embeddings. Зависимости проверены pip-audit при сборке приложения: 127packages, известных уязвимостей не найдено на момент проверки. Это снимок, при обновлении аудит повторяют.
