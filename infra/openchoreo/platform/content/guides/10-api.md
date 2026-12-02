# HTTP API для разработчика

Workbench обслуживает UI и /api на одном origin. Полная актуальная схема доступна по относительному openapi.json, Swagger — docs. При gateway-prefix он должен присутствовать в базовом URL. Настройка BASE_PATH задаётся сервером; UI разрешает все свои пути относительно внедрённого base. Не переносите endpoint API на отдельный origin без изменения схемы авторизации и CSRF-политики.

## Подготовить CLI

CLI использует отдельный приватный operator bearer; пароль учётной записи для него не подходит. Worker должен получать выделенный read-only bearer. Следующий пример рассчитан на Bash; клиент доверяет публичному CA внутреннего HTTPS (при необходимости задайте проверенный путь через curl --cacert). Не используйте -k. Значение токена вводится без отображения и не сохраняется в командной строке. Не включайте set -x. URL для этой локальной установки:

```sh
export WORKBENCH_URL='https://platform.localhost:18443'
read -rs -p 'Platform token: ' PLATFORM_TOKEN
printf '\n'
export PLATFORM_TOKEN
curl --fail-with-body --silent --show-error \
  -H "Authorization: Bearer $PLATFORM_TOKEN" \
  "$WORKBENCH_URL/api/overview"
```

Для общего хоста учтите: заголовок curl может кратковременно быть виден владельцу процесса/администратору через process inspection. Не используйте общие недоверенные shell sessions. Credentials не должны попадать в screen recordings или отчёты.

## Загрузить и спросить

```sh
curl --fail-with-body --silent --show-error \
  -H "Authorization: Bearer $PLATFORM_TOKEN" \
  -F 'file=@notes.md;type=text/markdown' \
  "$WORKBENCH_URL/api/documents"

curl --fail-with-body --silent --show-error \
  -H "Authorization: Bearer $PLATFORM_TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"question":"Что нужно проверить перед выпуском?","top_k":4}' \
  "$WORKBENCH_URL/api/chat"
```

Файл notes.md должен существовать локально и содержать разрешённый текст. Для поиска без генерации замените /api/chat на /api/search. Ответ chat содержит answer, sources, model, latency_ms. Каждый источник содержит document_id, title, excerpt, score. DELETE /api/documents/{id} удаляет документ и векторы; проверяйте ID перед выполнением.

## Асинхронное обучение и прогноз

```sh
curl --fail-with-body --silent --show-error \
  -H "Authorization: Bearer $PLATFORM_TOKEN" \
  -H 'Content-Type: application/json' \
  --data '{"seed":42,"n_estimators":50}' \
  "$WORKBENCH_URL/api/train"
```

Запомните job_id из 202. GET /api/jobs/{job_id} показывает queued/running/succeeded/failed, run_id и безопасное error. GET /api/experiments возвращает фактические metrics/params. GET /api/models возвращает зарегистрированные name/version/run_id/aliases. Для POST /api/predict передайте features из четырёх чисел и явную version из этого списка. Никогда не используйте URL произвольного model artifact.

401 означает отсутствие/истечение авторизации, 403 — недостаточная роль или отклонённый origin, 409 — конфликт состояния (пустая библиотека, занятое обучение или отсутствие модели), 422 — валидацию входа, 503 — недоступную зависимость. Уточняйте detail ответа: код не заменяет сообщение ошибки. /health проверяет процесс, /ready — БД; /metrics содержит реальные счётчики. Эти публичные endpoints не возвращают credentials.

Публичный GET /api/auth/config возвращает mode и login_url. В OIDC браузер переходит по login_url в code+PKCE вход; GET /api/session возвращает authenticated и user (id/email/name/role/permissions), без tokens. DELETE /api/session отзывает cookie и возвращает доверенный logout_url для перехода верхнего окна. POST /api/session с {"token":"…"} поддерживается только в режиме совместимости token; в OIDC этот обмен запрещён. Для автоматизации достаточно bearer, не сохраняйте cookie/token в git. После CLI завершите: unset PLATFORM_TOKEN. Guides и templates доступны через authenticated GET /api/guide и /api/templates; content содержит UTF-8 тексты, не секреты и не исполняемый model artifact.
