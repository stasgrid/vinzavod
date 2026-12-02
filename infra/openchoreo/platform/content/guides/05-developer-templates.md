# Разработка из рабочих шаблонов

Developer Hub раздаёт исходные файлы из ~/openchoreo/platform/content/templates. Manifest описывает имя и назначение; сам manifest не попадает в API files. Кнопки позволяют копировать выбранный файл, скачать его отдельно или получить весь шаблон в .tar. Архив не содержит credentials и model artifacts.

## Выбрать подходящий стартер

FastAPI service: main.py экспортирует app, слушает 8080 через uvicorn и предоставляет /health и /hello?name=…. Он подходит для лёгкой проверки native Component, promotion и rollback. requirements.txt фиксирует FastAPI/uvicorn; зависимости совпадают с проверенными версиями backend платформы. Это HTTP-стартер, а не поддельный inference: реальный прогноз вызывается через /api/predict.

Web application: один index.html с адаптивной страницей и формой, без CDN. Локальный сервер — Python stdlib http.server на 8080, health check — GET /. Пользовательский текст выводится через textContent. Если добавляете собственный frontend, не включайте PLATFORM_TOKEN в bundle: браузеру нужен серверный обмен на HttpOnly session или отдельная схема приложения.

Background worker: worker.py делает настоящий authenticated GET /api/overview. Его WORKBENCH_URL и PLATFORM_TOKEN поступают через env/Secret; во внутреннем профиле значением PLATFORM_TOKEN для worker служит отдельный read-only WORKER_READ_TOKEN, а не operator bearer. Между попытками всегда 60 секунд, timeout запроса — 10 секунд, redirect не пересылает bearer. JSON-логи содержат разрешённые счётчики и статусы; токены, тела ответа и исключения не печатаются. У worker нет HTTP endpoint: не назначайте ему фиктивный /health.

## Запустить локально

Скачайте архив и распакуйте в отдельную папку:

```sh
mkdir -p ~/ai-forge-sandbox/fastapi
cd ~/ai-forge-sandbox/fastapi
tar -xf '/путь/к/FastAPI service.tar'
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --host 127.0.0.1 --port 8080
```

Путь к скачанному архиву замените своим. Для web и worker читайте их README: сторонние Python пакеты им не нужны. Dockerfile каждого стартера запускает непривилегированный процесс. Python http.server пригоден для локального примера, но не является обещанием production web hosting.

## Перенести в OpenChoreo

Выберите Project developer-hub и Component с нужным типом. Файлы, команда запуска, порт и probe должны соответствовать стартеру. Текущая локальная установка может монтировать проверенные исходники в native Workload, а не выполнять Git build: проверяйте фактическую конфигурацию Component и Workload, не предполагайте наличие удалённого Git server.

Host image не становится автоматически доступен k3d nodes. Доставку образа и точные команды смотрите в ~/openchoreo/OPERATIONS.md и platform/docs/OPERATIONS.md. Не подключайте host Docker socket к приложению. Перед promotion проверьте /health, содержательный /hello, логи и revision. Храните исходники в git; секреты, пользовательские документы и объекты моделей — вне git.
