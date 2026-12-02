# Background worker

Периодическая проверка workbench /api/overview. Это реальный read-only запрос к платформе каждые 60 секунд после предыдущей попытки. Он не запускает training и не вычисляет качество модели. Timeout запроса — 10 секунд, тело ограничено 64 КиБ. Redirect запрещён, чтобы не переслать bearer токен на другой адрес.

## Локальный запуск

Требуется Python 3.12; сторонних пакетов нет. Задайте URL самого workbench, включая gateway-prefix, если он используется, но без /api/overview. Для этой локальной установки:

```sh
export WORKBENCH_URL='http://http-workbench-development-default-c52f5646.openchoreoapis.localhost:19080'
read -rs -p 'Platform token: ' PLATFORM_TOKEN
printf '\n'
export PLATFORM_TOKEN
python3 -u worker.py
```

Команда read рассчитана на Bash. После остановки: unset PLATFORM_TOKEN. Никогда не сохраняйте значение токена в source, README, Dockerfile, shell history или git. Токен вводится без отображения; он будет доступен процессу через окружение.

```sh
docker build -t ai-forge-starter-worker:local .
docker run --rm --env WORKBENCH_URL --env PLATFORM_TOKEN ai-forge-starter-worker:local
```

Внутри контейнера адреса *.localhost указывают на сам контейнер. Для container/Kubernetes запуска задайте доступный внутренний адрес workbench через WORKBENCH_URL; убедитесь, что NetworkPolicy разрешает доступ. Не публикуйте service на все интерфейсы хоста ради worker.

## Native Component

Исходник: ~/openchoreo/platform/content/templates/worker/worker.py. Команда: python -u worker.py. HTTP endpoint отсутствует; не задавайте несуществующий /health probe. Для liveness используйте состояние процесса, для функционального здоровья — фактические события overview_checked/http_error/connection_error в логах. Разрешённый egress нужен только до Workbench. PLATFORM_TOKEN берите из Secret/env; значение не должно попадать в Component/Workload YAML в git.

Worker печатает JSON с разрешёнными счётчиками, статусами зависимостей и кодом HTTP. Он не печатает токены, адрес запросов, тела ответов или исключения. При 401/403 проверьте Secret, при connection_error — service DNS/policy/readiness. Ошибки не вызывают бесконечный быстрый restart: между попытками всегда 60 секунд. SIGTERM/SIGINT завершает процесс; незавершённый HTTP-запрос ограничен timeout.
