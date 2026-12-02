# Эксплуатация внутренней AI/ML платформы

Рабочий каталог: `/home/stanislavgrid/openchoreo/platform`; контекст Kubernetes: `k3d-openchoreo`. Платформа работает на одной машине. Один Raft voter, PostgreSQL, локальные диски и Docker на том же хосте не обеспечивают HA. Ресурсы рассчитаны на CPU inference небольших моделей. Рабочие приложения, документы, векторы, модели и эксперименты настоящие; квоты и лимиты ограничивают совместную нагрузку.

## Регулярная проверка

```sh
cd /home/stanislavgrid/openchoreo/platform
~/.local/bin/kubectl --context k3d-openchoreo get pods -A
~/.local/bin/kubectl --context k3d-openchoreo get externalsecrets -A
~/.local/bin/kubectl --context k3d-openchoreo get clustersecretstores
python -m deploy.unseal --attempts 60 --retry-delay 2
```

Unseal проверяет `initialized=true` и использует существующие shares через stdin. Он никогда не создаёт новый кластер, не переписывает recovery material и не передаёт root token. Ручная команда `bao operator init` для этого экземпляра запрещена: при `initialized=false` сначала восстановите правильное хранилище.

Автоматизированные backup/health/resume/TLS jobs описаны в versioned `ops/`. Установленные настройки и состояние находятся в `~/openchoreo/private`; журналы закрыты правами текущего пользователя. Проверяйте exit code и status, а не только наличие файла. Не публикуйте kubeconfig, дампы, role hashes, secret manifests, signing keys или unseal shares.

## Перезапуск и обновление

Контейнеры Docker имеют restart policy. После обычной перезагрузки хоста оператор вручную разблокирует существующий OpenBao командой выше; health/resume автоматически восстанавливает только прерванное собственное backup-обслуживание с подтверждённым журналом. При отсутствии такого журнала он не запускает вручную остановленный кластер и не отменяет ручную блокировку OpenBao. После запуска дождитесь готовности Deployments, StatefulSets, ESO и приложений. Не снимайте `private/edge/maintenance.flag` при незавершённом обслуживании. Доступ через edge вернётся только после проверки готовности.

Перед обновлением получите проверенную резервную копию. Нативные OpenChoreo charts устанавливаются из official OCI с `--version 1.3.3`, с сохранёнными private values и узкими overrides. Сначала `helm template` и `python -m deploy.internal preflight --manifest PRIVATE_RENDERED_FILE`. Проверка отвергает latest/dev/nightly/main/master и отсутствующие теги. Локальный source chart содержит `0.0.0-latest-dev`: его нельзя использовать для production upgrade. ThunderID остаётся версии 1.0.1 с исходными криптографическими PVC; `setup.enabled=true` нужен для монтирования уже созданных ключей.

Образы приложения используют digest. `python -m deploy.apply runtime --image IMAGE` синхронизирует runtime и native training workflow. `python -m deploy.apply developer --image IMAGE` обновляет starter/worker/scheduled definitions. Проверьте фактические ready pods и их imageID; старый Ready ReleaseBinding не доказывает завершённый rollout. Продвижение starter в staging/production выполняется через ReleaseBinding, с проверкой `/version` и возможностью вернуть предыдущий release.

Custom component/resource types используют non-root, запрет privilege escalation, drop ALL, RuntimeDefault seccomp, read-only root и ограниченные writable volumes. `python -m deploy.internal harden-projects` включает Pod Security restricted только для ai-lab/ml-lab/developer-hub во всех трёх средах; системные namespaces и исходный default project требуют отдельной оценки. PVC local-path имеют Retain; заявленный размер PVC не является физической дисковой квотой. Следите за свободным диском хоста.

## Резервные копии и восстановление

`python -m deploy.recovery snapshot` создаёт согласованную холодную копию узла: maintenance → проверка отсутствия активного обучения/workflows → остановка k3d → копия K3s/server/token и всех local PV → запуск → unseal/readiness → age encryption → полная расшифровка, manifest/SHA256 и SQLite integrity. Пока идёт холодная копия, сервисы временно недоступны. Планируйте её на окно обслуживания. При активной работе backup завершится с ошибкой и должен повториться позже.

Дешифрующий ключ `private/recovery.agekey` исключён из пакета. Потеря этого ключа делает пакет невосстановимым. Хранение ключа и всех копий только на этой машине не защищает от потери машины. Внешнее место и независимое хранение ключа пока не настроены; локальный успех не подтверждает off-machine recovery.

Проверка пакета в НОВОМ приватном каталоге:

```sh
python -m deploy.recovery verify --archive /PRIVATE/BACKUP.tar.gz.age --identity /PRIVATE/recovery.agekey --output /PRIVATE/NEW-RESTORE
```

Команда публикует restore directory только после полной проверки аутентификации age, инвентаря и хешей. Для полного переноса нужны совместимые k3d/K3s, node name, local-path/PV layout, сохранённые Docker network/ports и актуальные образы. Сначала изолируйте целевую машину/сеть и не запускайте одновременно копию control plane с доступом к оригинальным backend. Проверка SQLite и изолированное восстановление PostgreSQL/OpenBao не являются полной репетицией восстановления всей машины.

OpenBao после миграции использует `raft-production-openbao-0`, storage path `/openbao/raft/raft`, node id `openbao-0`, кластерный адрес `https://127.0.0.1:8201` для одного voter. Исходный `data-openbao-0` сохранён. Конфигурация: `docs/production/openbao-raft.yaml`, official chart 0.25.6, pinned OpenBao 2.5.1. После возобновления записей простое переключение на старый file PVC теряет новые данные: сначала остановите writers и согласуйте актуальное состояние Raft. Не используйте старый том как автоматический rollback.

Для поддерживаемого Raft snapshot используйте `bao operator raft snapshot save /PRIVATE/file.snap` в закрытом рабочем каталоге, затем зашифруйте и проверьте. В 2.5.1 `save -` создаёт файл с именем `-`, это не stdout. Изолированная проверка сохранения/перезапуска/snapshot restore с исходным seal реализована в `python -m deploy.bao_storage verify --help`; передавайте только disposable copies, сохраняйте аудит и никогда не выполняйте init. Первичные источники и детали процедуры: `docs/research/2026-11-16-internal-recovery.md`.

Backup journal и maintenance имеют подтверждение владельца/контекста/container ID. Stop/start subprocess наследует блокировку: после аварийного завершения родителя resume ждёт завершения команды. При неизвестном результате таймаута stop нельзя полагаться на временное Running/Ready: журнал остаётся до подтверждённого состояния остановки. Если операция не может подтвердить безопасное продолжение, сохраняются maintenance и журнал для оператора. Не удаляйте их вслепую.

Для установки расписания:

```sh
/usr/bin/python -m deploy.healthcheck install-systemd --output-dir /home/stanislavgrid/.config/systemd/user
systemctl --user daemon-reload
systemctl --user enable --now ai-forge-backup.timer ai-forge-health.timer ai-forge-tls-renew.timer
systemctl --user list-timers 'ai-forge-*'
python -m deploy.healthcheck check
```

Backup: ежедневно 03:15 с небольшим случайным сдвигом, сохранение трёх последних подтверждённых копий. Удаление требует private success inventory и совпадения SHA256; неизвестные архивы не удаляются. Health: каждые 5 минут, TLS renewal: ежедневно 02:45. Для текущего пользователя включён linger, поэтому user manager работает после выхода из сеанса. Журналы: `private/logs/`; результаты/локальные предупреждения: `private/health-status.json`, `private/health-alert.json`. Проверка отдельно показывает состояние приложений и защиты данных; отсутствие внешней копии не маскируется зелёным статусом resilience. Оповещения доставляются только в локальные файлы.

При rollback выбирайте release, совместимый с текущими Pod Security и secret policies. Старые небезопасные pod templates могут быть отклонены admission. На текущем защищённом контуре проверены promotion версии 2.0.1 в staging и возврат на 2.0.0; development/staging/production оставлены на 2.0.0.

При отдельном восстановлении PostgreSQL переносите весь PGDATA с WAL, правами и пустыми служебными каталогами (включая pg_notify), а не только файлы. Запускайте рабочую копию на точно совместимом образе в изолированной сети, сохраняя оригинал неизменным. Проверка текущего cold checkpoint запустила физическую копию всех3БД и загрузила/выполнила все9восстановленных skops моделей; подробности в VERIFICATION.md.
