# Локальный E2B Embed

Фабрика обращается к E2B SDK через `127.0.0.1:13000`. Панель доступна на порту `13001`, а трафик песочниц проходит через `13002`. Эти три порта QEMU перенаправляет в гостевую Ubuntu на `3000`, `3001` и `3002`. Внутри гостя Docker Compose запускает E2B Embed. Версия Compose-файла и образы закреплены в [REVISION](embed/REVISION) и [.env.example](embed/.env.example).

## Хост и гостевая машина

Исходный профиль рассчитан на Linux x86-64 с Podman, AMD SVM, доступом к `/dev/kvm` и вложенной виртуализацией. Служба выделяет гостю 6 vCPU и 8 ГиБ памяти. Для первого запуска Embed гостю нужны минимум 20 ГиБ свободного диска, Docker Engine 27+ и Compose 2.24+. Полный список требований приведён в [инструкции E2B этой версии](https://github.com/e2b-dev/runtime/blob/9d24b56b23dc12eeaa1807ec02ac92f18168316e/embed/compose/README.md).

На новом хосте выполните из каталога `infra/e2b` команды ниже. Понадобятся `ssh-keygen`, `qemu-img`, `cloud-localds` и официальный образ Ubuntu Server 24.04 Cloud Image для amd64. Пример создаёт новый диск. При переносе существующей машины используйте её собственные диск и ключ.

```bash
(
  set -eu
  umask 077
  vm="$HOME/.local/share/software-factory/e2b-embed/vm"
  mkdir -p "$(dirname "$vm")"
  mkdir "$vm"
  ssh-keygen -q -t ed25519 -N '' -f "$vm/vm-ops"
  sed "s|__VM_PUBLIC_KEY__|$(cat "$vm/vm-ops.pub")|" vm/user-data.example > "$vm/user-data"
  cloud-localds "$vm/cloud-init.iso" "$vm/user-data" vm/meta-data
  qemu-img convert -O qcow2 noble-server-cloudimg-amd64.img "$vm/root.qcow2"
  qemu-img resize "$vm/root.qcow2" 64G
  install -m 600 vm/ssh_config "$vm/ssh_config"
  podman build -t localhost/factory-e2b-kvm:fedora43 build/
  install -Dm644 systemd/factory-e2b-vm.service "$HOME/.config/systemd/user/factory-e2b-vm.service"
  systemctl --user daemon-reload
  systemctl --user enable --now factory-e2b-vm.service
)
```

SSH слушает на `127.0.0.1:12222`. При первом входе сверьте отпечаток ключа хоста с выводом cloud-init в `vm/serial.log`. После сверки сохраните ключ в `vm/known_hosts` рядом с `ssh_config`. Этот профиль SSH используется и для штатного выключения гостя.

## Запустить Embed внутри гостя

Установите Docker с Compose и зависимости хоста из инструкции E2B. Скопируйте `embed/compose.yaml`, `embed/compose.override.yaml` и `embed/.env.example` в `/opt/e2b-embed/`, а `systemd/factory-e2b-embed.service` — в `/etc/systemd/system/` гостя. Затем в госте выполните:

```bash
cd /opt/e2b-embed
sudo cp -n .env.example .env
sudo docker compose config --quiet
sudo systemctl daemon-reload
sudo systemctl enable --now factory-e2b-embed.service
sudo docker compose ps
```

При первом старте Embed создаёт ключ команды и собирает базовый шаблон. Сервис гостя устанавливает `HUGEPAGES=1024`. Проверку реального создания песочницы запускает `sudo docker compose --profile test run --rm smoke`.

## Подключить фабрику на хосте

Поместите ключ команды из `/run/e2b/team-api-key` контейнера `ready` в `~/.config/software-factory/e2b-embed-key` с правами `0600`. Установите [настройки портов](systemd/e2b-embed.conf) в `~/.config/systemd/user/software-factory.service.d/e2b-embed.conf`, выполните `systemctl --user daemon-reload` и перезапустите Python-службу фабрики после завершения активных задач.

[Клиент фабрики](../../factory/e2b_runtime.py) · [Тесты интеграции](../../tests/test_e2b_factory.py) · [Настройка подключения](../../docs/SOFTWARE-FACTORY.ru.md)
