# FastAPI service

Рабочий HTTP-стартер для локального Developer Hub. Это лёгкий API для проверки доставки и promotion/rollback, без загрузки ML-зависимостей.

## Запуск

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8080
```

```sh
curl --fail http://127.0.0.1:8080/health
curl --fail --get --data-urlencode 'name=Команда' http://127.0.0.1:8080/hello
```

Ответ /health: {"status":"ok"}. /hello возвращает JSON-приветствие с переданным именем, валидирует длину (1–100 символов). Схема: /openapi.json. Тестовые имена не являются учётными данными.

## Контейнер и OpenChoreo

```sh
docker build -t ai-forge-starter-api:local .
docker run --rm -p 127.0.0.1:8080:8080 ai-forge-starter-api:local
```

Для локального native Component используйте main.py, команду uvicorn main:app --host 0.0.0.0 --port 8080 и HTTP endpoint 8080. Readiness/liveness: GET /health. Исходный каталог платформы: ~/openchoreo/platform/content/templates/fastapi.

В локальной установке root-runbook описывает доставку образов/исходников: ~/openchoreo/OPERATIONS.md. Не предполагается, что host Docker image автоматически виден каждому Kubernetes node. Компонент starter-api в developer-hub служит лёгким примером доставки между окружениями; тяжёлые AI/ML зависимости остаются в development.

Не добавляйте PLATFORM_TOKEN в образ или этот файл. Если приложению нужен prediction, получайте токен из secret env и вызывайте только настроенный локальный endpoint с ограниченным timeout. /hello специально не выполняет сетевых вызовов и не притворяется ML inference. Реальный прогноз зарегистрированных версий доступен через workbench /api/predict.
