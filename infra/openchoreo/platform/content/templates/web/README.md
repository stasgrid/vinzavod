# Web application

Самодостаточный web-стартер: index.html содержит всю разметку, стили и простую форму. Пользовательский ввод выводится через textContent, без вставки HTML. Нет CDN, отслеживания или внешних запросов.

## Запуск

Требуется Python 3.12; requirements.txt не содержит сторонних пакетов.

```sh
python3 -m http.server 8080 --bind 127.0.0.1
curl --fail http://127.0.0.1:8080/
```

Откройте http://127.0.0.1:8080 и отправьте форму с именем. При локальной проверке не запускайте сервер из каталога с секретами: http.server публикует содержимое текущей директории.

```sh
docker build -t ai-forge-starter-web:local .
docker run --rm -p 127.0.0.1:8080:8080 ai-forge-starter-web:local
```

## OpenChoreo

Для native Component публикуйте HTTP endpoint 8080. Команда: python -m http.server 8080 --bind 0.0.0.0; рабочий каталог должен содержать только index.html. Health probe: GET /. Исходники в ~/openchoreo/platform/content/templates/web. Доставка в текущий локальный кластер описана в ~/openchoreo/OPERATIONS.md.

Это статическая демонстрация локальной среды. Для backend-запросов добавьте same-origin API с серверной авторизацией. Не помещайте PLATFORM_TOKEN в HTML/JavaScript или URL. Браузерная сессия AI Forge создаётся через HttpOnly cookie и не передаётся этому отдельному приложению автоматически. Не открывайте локальную лабораторию в интернет.
