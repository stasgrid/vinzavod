# Runbook центра автоматизации

Эксплуатация портала и Rust-движка: запуск, обновление, откат, резервные копии, инциденты.

## 1. Компоненты

| Компонент | Адрес | Unit (systemd --user) | Бинарник |
|---|---|---|---|
| Портал (OIDC, страницы, прокси) | 127.0.0.1:8787 | `software-factory-web.service` | `~/.local/libexec/software-factory/factory-web` |
| Rust-движок (центр) | 127.0.0.1:8793 | `software-factory-engine-rs.service` | `~/.local/libexec/software-factory/factory-engine` |
| Python-движок (агентные задачи, наследие) | 127.0.0.1:8792 | `software-factory.service` | `factory/app.py` |

Портал ведёт в Rust-движок `/api/changes`, `/api/process`, `/api/improvements`, `/api/workflows`, `/api/templates`, `/api/mcp`, `/api/ownership`, `/api/me`, `/hooks/*` и `/mcp`, а также чтения `/api/tasks*`. Остальное идёт в Python.

**Данные:** `~/software-factory/data`.
- `changes/records` — запросы фабрики изменений;
- `changes/workspace` — репозиторий правил, тикеты, регламенты;
- `changes/process` — журналы, модели BPMN, задачи на улучшение;
- `changes/workflows`:
  - `repo` — git с workflow;
  - `executions` — исполнения;
  - `catalog` — шаблоны команд;
  - `registry.json` — MCP-серверы;
  - `tokens.json` — токены вебхуков;
  - `secrets.env` — значения секретов, права 600;
- `changes/mcp/keys.json` — хеши ключей MCP;
- `changes/ownership.json` — карта владения;
- папки задач Python-движка.

## 2. Запуск, остановка, проверка

```bash
systemctl --user restart software-factory-engine-rs.service software-factory-web.service
systemctl --user status software-factory-engine-rs.service
journalctl --user -u software-factory-engine-rs.service -n 100
curl -s http://127.0.0.1:8793/healthz -o /dev/null -w '%{http_code}\n'   # 204
curl -s http://127.0.0.1:8793/metrics | grep ^factory_
```

**Ограничения:**
- Не перезапускать `software-factory.service` во время агентного запуска: Python-движок теряет запуск.
- Не перезапускать Docker.

При старте движок пишет предупреждения:
- `FACTORY_ADMINS is not set` — нет ролей, любой вошедший пользователь — администратор;
- `FACTORY_EGRESS=allow-loopback` — ослаблена политика исходящих запросов;
- `Codex CLI не найден` — фабрика изменений и проектировщик недоступны.

## 3. Обновление

```bash
cd ~/software-factory/rust
bash ci.sh                                    # все проверки должны пройти
cargo build --release -p factory-engine -p factory-web
cd ~/.local/libexec/software-factory && cp factory-engine factory-engine.prev && cp factory-web factory-web.prev
install -m 755 ~/software-factory/rust/target/release/{factory-engine,factory-web} ~/.local/libexec/software-factory/
systemctl --user restart software-factory-engine-rs.service software-factory-web.service
```

После обновления проверить `/healthz`, страницы `/map` и `/automations`, а также `bash ops/backup-verify.sh`.

## 4. Откат

- **Бинарники:** вернуть `*.prev` на место и перезапустить units.
- **Маршрутизация на Python:** убрать из `ExecStart` портала флаги `-changes-backend` и `-reads-backend`. Всё пойдёт в Python-движок, кроме возможностей, которых в Python нет (process mining, workflow, карта, каталог, MCP).
- **Данные:** восстановить из резервной копии (раздел 5).

## 5. Резервные копии

- `ops/backup.sh` — архив `data/` с правами 600, контрольной суммой и хранением 14 последних копий в `~/software-factory-backups`.
- `ops/backup-verify.sh` — доказывает, что копия восстанавливается:
  1. восстанавливает последнюю копию во временный каталог;
  2. поднимает второй движок на :8899;
  3. сверяет его ответы с живым движком, включая git-историю workflow.
- `ops/restore.sh ARCHIVE DIR` — восстанавливает только в пустой каталог.

Ежедневный запуск в 03:30 с проверкой:

```bash
cp ~/software-factory/ops/software-factory-backup.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now software-factory-backup.timer
```

Архив содержит секреты (`secrets.env`, токены вебхуков, хеши ключей MCP). Хранить его как секрет.

**Восстановление на стенде:**
1. Остановить движок и портал.
2. `bash ops/restore.sh <архив> ~/software-factory/data.restored`.
3. Поменять каталоги местами.
4. Запустить units.

## 6. Конфигурация

| Переменная | Где | Значение |
|---|---|---|
| `FACTORY_ADMINS` | движок | e-mail администраторов через запятую. Только они регистрируют MCP-серверы, разрешают инструменты, выдают ключи с правом write и правят карту владения |
| `FACTORY_EGRESS` | движок | по умолчанию строгая политика; `allow-loopback` — только для стенда разработки |
| `FACTORY_EXECUTIONS_DAYS` | движок | сколько дней хранить исполнения workflow (90) |
| `FACTORY_EGRESS_DENY` | движок | сети, недоступные workflow (через запятую, CIDR): собственные адреса хоста, мосты контейнеров, в кластере — сети узлов, подов и сервисов |
| `FACTORY_SECRETS_FILE` | движок | путь к файлу секретов (по умолчанию `changes/workflows/secrets.env`); права 600 или 640 |
| `FACTORY_CODEX_BIN` | движок | путь к Codex CLI |
| `-scheduler off` | движок (флаг) | без планировщика: для второго движка на копии данных (так его запускает `backup-verify.sh`) |
| `FACTORY_OIDC_ISSUER`, `FACTORY_OIDC_CLIENT_ID`, `FACTORY_OIDC_CLIENT_SECRET_FILE`, `FACTORY_OIDC_REDIRECT_URL` | портал | вход через OIDC. Обратный адрес — `http://<loopback>/auth/callback` или `https://<хост>/auth/callback` за TLS-ingress. Без OIDC портал слушает только loopback |

## 7. Безопасность в эксплуатации

- **Ключ MCP утёк:** отозвать на странице «Автоматизации», блок «Агенты», или через `DELETE /api/mcp/keys/{имя}`. Ключ перестаёт работать сразу.
- **Токен вебхука утёк:** удалить запись workflow из `changes/workflows/tokens.json` и пересохранить workflow. Выдаётся новый токен, внешней системе нужно передать новый адрес.
- **Секрет сменился:** поправить `secrets.env` (права 600). Перезапуск не нужен: файл читается при каждом запуске workflow.
- **Исходящие запросы workflow и MCP** не уходят на loopback, link-local (метаданные облака), multicast, в unspecified и в сети `FACTORY_EGRESS_DENY`, и не следуют редиректам. Остальные частные сети открыты.
- **Секреты в workflow:** обычный пользователь может направить уведомление на адрес из секрета (`{{ secrets.ИМЯ }}` целиком в адресе). Любое другое использование секрета — в своём адресе, заголовке, тексте, поле — сохраняет только администратор.
- **Изменяющий MCP-инструмент** выполняется только после согласования человеком в том же исполнении, даже если инструмент стал изменяющим после сохранения workflow.
- **Бриф команде** уходит только после утверждения задачи и только один раз.

## 8. Кластер

1. Собрать образ из чистого клона: `podman build -f deploy/Containerfile -t <registry>/software-factory:<sha> .`.
2. Заполнить в `deploy/k8s/software-factory.yaml` образ, хост, `FACTORY_ADMINS`.
3. Создать секреты `software-factory-oidc` и `software-factory-secrets` (команды в манифесте).
4. Смонтировать Codex CLI в `/opt/codex`.
5. `kubectl apply -f deploy/k8s/software-factory.yaml`.

Ограничения:
- Одна реплика, стратегия Recreate: состояние — файлы на одном томе.
- Python-движок в кластер не переносится. Кабинетные действия агентных задач остаются на стенде до завершения миграции.

## 9. Инциденты

| Признак | Что проверить | Действие |
|---|---|---|
| Движок отвечает 403 «Unknown host» | Host запроса | движок отвечает только на loopback-адрес; ходить через портал или на 127.0.0.1 |
| Портал отвечает 502 | `systemctl --user status software-factory-engine-rs` | перезапустить движок; смотреть журнал |
| Вебхук отвечает 423 | workflow на паузе | включить на странице workflow |
| Вебхук отвечает 200 и `duplicate: true` | ключ дедупликации совпал | ожидаемо; окно — `dedupe_hours` |
| Исполнения висят в `waiting_timer` | срок `resume_at_ms`; workflow не на паузе | планировщик будит раз в минуту; при паузе ждут включения |
| Исполнения `failed` с «запрещён политикой» | адрес цели | цель на loopback или в метаданных — так и задумано; для стенда разработки `FACTORY_EGRESS=allow-loopback` |
| `MCP-сервер не ответил за 60 с` | доступность сервера, ключ в `secrets.env` | обновить каталог сервера на странице «Автоматизации» |
| Растёт `factory_workflow_executions{status="failed"}` | `/automations`, исполнения workflow | смотреть ошибку узла; поставить на паузу, если шумит |
| Нет места на диске | `du -sh data/changes/workflows/executions` | уменьшить `FACTORY_EXECUTIONS_DAYS` |

## 10. Мониторинг

Prometheus собирает `/metrics` движка. Рекомендуемые оповещения:
- рост `factory_workflow_executions{status="failed"}`;
- `factory_workflow_executions{status="waiting_approval"}` долго больше нуля — согласования ждут людей;
- `factory_mcp_tool_calls_total{result="error"}`;
- `factory_model_call_errors_total`;
- недоступность `/healthz`.
