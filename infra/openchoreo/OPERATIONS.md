> Действующий внутренний HTTPS/SSO production-профиль: /home/stanislavgrid/openchoreo/platform/docs/production/OPERATIONS.md . Для OpenBao используйте versioned `python -m deploy.unseal` из каталога platform; старые bootstrap/init команды не применяйте к существующему хранилищу.

# OpenChoreo на этой машине

Установлена версия 1.3.3: control plane, data plane, workflow plane и observability plane. Локальный кластер `k3d-openchoreo` работает в Docker. Это установка для одного рабочего компьютера, без высокой доступности и без внешних резервных копий.

## Вход

- Консоль: http://openchoreo.localhost:18080
- Логин: `admin@openchoreo.dev`
- Пароль: `private/admin.txt` (права 0600).
- API: http://api.openchoreo.localhost:18080

Пароли и OAuth secrets сгенерированы случайно. Полный набор находится в `private/credentials.json`. Материал восстановления OpenBao — `private/openbao-init.json`. Каталог установки и `private` имеют права 0700. Не публикуйте эти файлы. Потеря материала восстановления может сделать сохранённые секреты недоступными.

## Запуск после остановки или перезагрузки

Docker включён в автозапуск; контейнеры кластера используют `unless-stopped`. OpenBao намеренно запускается запечатанным после перезапуска. Для разблокировки используется локальный файл восстановления:

```bash
~/.local/bin/k3d cluster start openchoreo
python3 ~/openchoreo/bootstrap-openbao.py --unseal-only
~/.local/bin/kubectl --context k3d-openchoreo wait -n openbao --for=condition=Ready pod/openbao-0 --timeout=180s
```

Скрипт разблокировки не переписывает секреты. Для проверки входа:

```bash
python3 ~/openchoreo/verify-login.py
```

Остановка с сохранением состояния:

```bash
~/.local/bin/k3d cluster stop openchoreo
```

`k3d cluster delete` удаляет кластер и его локальные данные; это не команда остановки.

## Проверка состояния

```bash
~/.local/bin/kubectl --context k3d-openchoreo get pods -A
~/.local/bin/kubectl --context k3d-openchoreo get pvc -A
~/.local/bin/helm --kube-context k3d-openchoreo list -A
docker stats --no-stream k3d-openchoreo-server-0
```

Бинарные файлы `k3d`, `kubectl`, `helm`, `occ` установлены в `~/.local/bin`. Контекст Kubernetes указывайте явно, особенно если добавите другие кластеры.

## Применённые ограничения

- API Kubernetes 6550 и remote connect 30443 доступны только через 127.0.0.1.
- Console/API 18080, workloads 19080 и observer 11080 привязаны к 127.0.0.1 и шлюзу отдельной Docker-сети 172.29.0.1. Привязок к LAN-адресу и 0.0.0.0 нет. Доступ через Docker-шлюз нужен внутренним компонентам.
- Локальный registry 10082 доступен только через Docker-шлюз. Публичных интерфейсов Argo, OpenSearch и OpenSearch Dashboards нет.
- Kubernetes Secrets зашифрованы при хранении. OpenBao использует постоянные тома, шифрует секреты и записывает аудит; dev mode отключён.
- Пароли bootstrap Thunder передаются через Secret, OAuth secret публикации образа — через отдельный Secret каждого workflow, без сохранения в его параметрах.
- NetworkPolicy ограничивают входящие соединения к OpenBao, Thunder и OpenSearch. Самостоятельная регистрация пользователей отключена. Демо-пользователи OpenSearch заменены приватным администратором.
- Данные Thunder, Backstage, OpenBao, registry и наблюдаемости сохраняются на локальных томах. Лимит узла: 16 ГБ RAM, 16 CPU; дополнительный swap до 4 ГБ.

Внешний интерфейс использует HTTP на loopback; эта конфигурация не предназначена для публикации в интернет. OpenSearch использует внутренние сертификаты из локальной конфигурации его chart. Перед организацией внешнего или многопользовательского доступа нужны отдельная схема TLS, доверия и резервного копирования. Образы сторонних зависимостей и их дайджесты можно проверить в Kubernetes; список chart-версий доступен через Helm.

## Проверочные приложения

`react-starter` развёрнут из готового образа; `greeting-service` собран из официального `openchoreo/sample-workloads`, commit `0b8ae2b15ca189507a0c86dff7cbc4f6ec0e16fd`.

```bash
curl 'http://development-default.openchoreoapis.localhost:19080/greeting-service-greeter-api/greeter/greet?name=DevOps'
```

Проверены OAuth-вход администратора, отклонение стандартного пароля, авторизованный API-запрос, полный цикл сборки/публикации/развёртывания, сетевой запрет для OpenBao и сохранность секретов после замены pod.

Исходники и адаптированные values: `openchoreo-1.3.3/`. Исследование AI Hero с первичными источниками: `RESEARCH.md`. Журнал установки: `install-secure.log`. `prepare-secure.py` не пересоздаёт уже подготовленные credentials. Повторная установка chart выполняется адаптированным `install/k3d/k3d-install.sh`; перед обновлением сохраняйте конфигурацию и данные.
