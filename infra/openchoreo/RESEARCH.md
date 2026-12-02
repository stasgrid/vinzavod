# OpenChoreo 1.3.3: исследование локальной установки

Дата: 15 ноября 2026. Цель: установка всех planes на Fedora 43 с Docker 29 и k3d 5.9.0. Изучены официальные документы и исходники тега `v1.3.3`; локальная копия: `/home/stanislavgrid/openchoreo/openchoreo-1.3.3`. Это исследование условий установки, а не отчёт об успешном развёртывании. Итоговую работоспособность нужно подтвердить на машине.

## Выбор установки и совместимость

Для пользователя подходит `install/k3d/k3d-install.sh --version 1.3.3 --with-build --with-observability`. Скрипт берёт values и манифесты из локального checkout, а основные charts — из официального OCI registry. Без `--version` версия charts не фиксируется. Скрипт проверяет наличие `docker`, `k3d`, `kubectl`, `helm` и доступность Docker daemon. Существующий кластер с указанным именем не пересоздаётся. [Исходник установщика v1.3.3](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/k3d-install.sh).

Ручной README single-cluster ориентирован на разработчиков и использует charts из checkout. Поэтому смешивать его команды с OCI-установкой без необходимости не следует. [README v1.3.3](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/single-cluster/README.md).

Fedora 43 присутствует в поддерживаемых Docker ОС; официальная команда `systemctl enable --now docker` включает запуск Docker после загрузки. k3d 5 требует Docker не ниже 20.10.5. Это необходимые условия, а не отдельная гарантия всех комбинаций Docker 29, k3d 5.9.0 и выбранного k3s. Практическое подтверждение — создание кластера, `Ready` узла и работа pod network. [Docker Fedora](https://docs.docker.com/engine/install/fedora/), [требования k3d](https://k3d.io/stable/).

## Адаптация занятого порта 8080

Внешний HTTP-порт можно заменить на 18080, оставив внутренний порт Gateway 8080. В `single-cluster/config.yaml` требуется mapping `18080:8080` на `loadbalancer`. В `values-cp.yaml` параметр `gateway.httpPort` остаётся 8080. k3d описывает mapping в формате host:container. [Конфигурация OpenChoreo](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/single-cluster/config.yaml), [values control plane](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/single-cluster/values-cp.yaml), [формат k3d](https://k3d.io/stable/usage/configfile/).

Публичные URL должны согласованно использовать `:18080`: API `publicUrl`, Backstage `baseUrl`, OIDC issuer/JWKS/authorization/token, Thunder `configuration.server.publicUrl`, `configuration.gateClient.port`, origins/CORS, OAuth callback и resource identifiers; также API URL и origins observability. Нельзя глобально менять все внутренние порты 8080: они принадлежат и другим сервисам. Thunder gateClient содержит числовой порт отдельно от URL. [Thunder values](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/common/values-thunder.yaml), [control plane values](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/single-cluster/values-cp.yaml), [observability values](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/single-cluster/values-op.yaml).

Отдельная ловушка: `samples/getting-started/workflow-templates/generate-workload-k3d.yaml` использует `http://host.k3d.internal:8080` в defaults `oauth-token-url` и `api-server-url`. Оба нужно перевести на 18080, иначе сборка сможет создать image, но публикация Workload через API завершится ошибкой. Этот вывод следует из defaults шаблона и новой схемы портов. [Workflow template](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/workflow-templates/generate-workload-k3d.yaml).

`install/quick-start/occ-login.sh` также жёстко подставляет `:8080` к HTTPRoute hostname; перед последующим использованием этого отдельного helper требуется адаптация. [CLI login helper](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/quick-start/occ-login.sh).

CoreDNS rewrite переводит `*.openchoreo.localhost` в `host.k3d.internal`: запросы pod идут через опубликованный host port. Поэтому публиковать порт только на host loopback без дополнительной проверки нельзя: pod обращается к адресу Docker host gateway. Изменять само DNS rewrite при переходе 8080 → 18080 не требуется. Последние два предложения — вывод из указанной схемы. [CoreDNS override](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/common/coredns-custom.yaml).

## Что проверять при запуске

Установщик ожидает Deployment control plane, сертификаты агентов и ExternalSecrets; для Prometheus/Alertmanager ждёт появления StatefulSet, создаваемых оператором. Часть Helm-команд выполняется без `--wait`, поэтому строка завершения сама по себе недостаточна для вывода о готовности каждого сервиса. [Установщик](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/k3d-install.sh).

Практическая проверка должна включать:

1. `kubectl --context k3d-openchoreo get nodes`, затем pods, deployments, statefulsets, PVC, ExternalSecrets, Gateway и HTTPRoute во всех namespaces. Успешные Job pods могут иметь статус `Completed`.
2. HTTP GET Console и API health; внутри control-plane chart API probe использует `/health`, Backstage — `/healthcheck`. [API Deployment](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/helm/openchoreo-control-plane/templates/openchoreo-api/deployment.yaml), [Backstage Deployment](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/helm/openchoreo-control-plane/templates/backstage/deployment.yaml).
3. OAuth token request к `http://thunder.openchoreo.localhost:18080/oauth2/token` с `grant_type=client_credentials`, `client_id=openchoreo-system-app`, `client_secret=openchoreo-system-app-secret`, `scope=system`, `resource=http://thunder.openchoreo.localhost:18080/mcp`; затем read-only GET Thunder `/applications` с Bearer. Токен в журнал не выводить. Это тот же обмен, что использует официальный login helper; тест подтверждает OAuth/Thunder, а не пользовательский вход в Console. [CLI login helper](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/quick-start/occ-login.sh).
4. Пользовательский вход в Console: `admin@openchoreo.dev` / `Admin@123`. Проверить отсутствие перехода на старый порт и доступность зарегистрированных planes. Эти credentials создаются bootstrap Thunder. [Thunder bootstrap](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/common/values-thunder.yaml).

Для OpenSearch проверить host `vm.max_map_count >= 262144`. Значение меньше порога может приводить к отказу bootstrap; менять нужно host, даже когда OpenSearch работает в контейнере. [Официальная документация OpenSearch](https://docs.opensearch.org/latest/install-and-configure/install-opensearch/).

Для Fedora не требуется заранее отключать firewalld: Docker интегрирует bridge interfaces в зону `docker` и создаёт forwarding policy. При проблемах сети сначала проверять конкретный маршрут, DNS и Docker firewall rules. Документация предупреждает, что отключение управления iptables/ip6tables обычно ломает container networking. [Docker firewall](https://docs.docker.com/engine/network/packet-filtering-firewalls/).

## Перезагрузка и сохранность

k3d v5.9.0 назначает узлам с включённым restart политику `unless-stopped`. Docker запускает такие контейнеры после своего рестарта, если они не были остановлены вручную. Поэтому обычная перезагрузка предполагает включённый Docker service; после `k3d cluster stop openchoreo` нужен `k3d cluster start openchoreo`. Фактическую политику следует проверить через `docker inspect`, состояние service — через `systemctl is-enabled docker`. [Исходник k3d](https://github.com/k3d-io/k3d/blob/v5.9.0/pkg/runtimes/docker/translate.go), [семантика Docker restart](https://docs.docker.com/engine/containers/start-containers-automatically/).

Upstream local OpenBao работает в dev mode, где данные хранятся в памяти и исчезают при рестарте процесса. `postStart` восстанавливает только перечисленные demo secrets и policies. Добавленные пользователем секреты нельзя считать устойчивыми к перезагрузке. [OpenBao values](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/common/values-openbao.yaml), [OpenBao dev mode](https://openbao.org/docs/concepts/dev-server/).

Для registry включён PVC. У Backstage SQLite persistence по умолчанию выключен и используется `emptyDir`. Наличие PVC у других компонентов проверяется по реально установленным charts; оно не заменяет резервную копию и не гарантирует сохранность при удалении k3d node/cluster. [Registry values](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/single-cluster/values-registry.yaml), [Backstage values](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/helm/openchoreo-control-plane/values.yaml), [удаление контейнеров k3d](https://github.com/k3d-io/k3d/blob/v5.9.0/pkg/runtimes/docker/container.go).

Ограничение воспроизводимости upstream: workflow template использует CLI image `latest-dev`, remote-connect values — agent tag `latest-dev`; отдельные registry chart upgrades не фиксируют версию. Основной `--version 1.3.3` не делает все транзитивные компоненты неизменяемыми. [Workflow template](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/workflow-templates/generate-workload-k3d.yaml), [control plane values](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/single-cluster/values-cp.yaml), [установщик](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/k3d-install.sh).

## Дополнение: защищённый локальный профиль

По уточнённому требованию пользователя нужен защищённый локальный стенд. Ниже описан профиль, который заменяет исходную demo-схему. Он не превращает одиночный k3d на рабочей станции в production HA-инфраструктуру. Сведения о keys проверены также через `helm show values` и извлечённые charts: OpenBao `0.25.6`, digest `sha256:492414afb1e9e95a34d4358f1844876b1f08c73ca6e4ae853c51047cf818886e`; ThunderID `1.0.1`, digest `sha256:f54599dc3715fe054576c4a8351b7346f153205d17f6b553f82fab11c4536218`. Это first-party OCI artifacts; просмотренные локальные копии расположены в `/tmp/openchoreo-research-openbao/openbao` и `/tmp/openchoreo-research-thunder/thunderid`.

### OpenBao: persistent standalone

Нужны `server.dev.enabled=false`, `server.standalone.enabled=true`, `server.dataStorage.enabled=true`, `server.dataStorage.size`, `server.dataStorage.storageClass`, `server.dataStorage.mountPath=/openbao/data`. В `server.standalone.config` выбирается `storage "file" { path = "/openbao/data" }`. Это одиночный StatefulSet, который нельзя масштабировать как HA. `server.postStart=[]` полностью убирает demo seed с известным `BAO_TOKEN=root`; вместо него выполняется отдельная bootstrap-фаза. В values и ConfigMap не следует помещать root token или unseal key. [OpenBao Helm configuration](https://openbao.org/docs/platform/k8s/helm/configuration/), [официальный chart artifact](https://github.com/openbao/openbao-helm/pkgs/container/charts%2Fopenbao), [проверенные values](/tmp/openchoreo-research-openbao/openbao/values.yaml).

Порядок установки: установить StatefulSet без ожидания Ready, дождаться запуска контейнера; проверить `bao status -format=json`; только при `initialized=false` выполнить `bao operator init -format=json`; сохранить результат в каталоге `0700`, файле `0600`, с `umask 077`, не выводя содержимое в tool output/log. После init выполнить unseal; после обычного restart потребуется повторный unseal. Передавать ключ через аргумент shell/CLI нежелательно: он попадает в историю и может быть виден в process listing. Для автоматизации возможен POST `/v1/sys/unseal` с JSON через stdin либо интерактивный stdin `bao operator unseal`. Локальный ключ и root token на том же host дают удобство восстановления, но компрометация этой учётной записи раскрывает и их. [Init](https://openbao.org/docs/commands/operator/init/), [Unseal](https://openbao.org/docs/commands/operator/unseal/).

Default chart readiness проверяет unsealed состояние; upstream `helm ... --wait` до bootstrap приводит к зависанию/timeout. Не маскировать sealed состояние через `sealedcode=200` ради формального Ready. Только после unseal, настройки Kubernetes auth, KV v2 и policies следует создавать ClusterSecretStore/ExternalSecrets. Bootstrap должен быть повторяемым: `init` нельзя запускать на уже инициализированном storage. Данный порядок следует из поведения init/unseal и [readiness шаблона chart](/tmp/openchoreo-research-openbao/openbao/templates/server-statefulset.yaml).

Новые secrets генерировать один раз и согласованно использовать во всех потребителях: backstage backend/client, OAuth RCA/observer/FinOps/workload publisher/system app, OpenSearch credentials, пользовательские пароли. Demo placeholders GitHub/Jenkins не заменяют действительную интеграцию. Политики upstream writer разрешают широкий `secret/*` и `bound_service_account_names="*"` для workflow namespace; для более строгой изоляции нужны отдельные paths и имена ServiceAccount с сохранением работоспособности workflow. Установка OpenBao без dev mode также требует явного включения KV v2 на `secret`, поскольку dev mode делал это автоматически. [Исходные bootstrap команды](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/common/values-openbao.yaml).

### Thunder и Backstage

Параметры Helm chart для Thunder управляют PVC на 1 GiB, стратегией Recreate и отключением HPA. Важное уточнение: chart `1.0.1` создаёт database PVC и при `persistence.enabled=false`, если хотя бы один из четырёх database types равен `sqlite`. Поэтому SQLite-профиль OpenChoreo уже подразумевает PVC. Дополнительно setup создаёт PVC для signing/AES keys (`certs.persistence.*`) и Direct Auth Secret (`secrets.persistence.*`); их также нужно сохранять и резервировать вместе с DB. [PVC template](https://github.com/thunder-id/thunderid/blob/v1.0.1/install/helm/templates/pvc.yaml).

`setup.admin.passwordRef.name/key` и `setup.admin.usernameRef.name/key` позволяют взять default Thunder admin из существующего Secret; незаданный password генерируется chart. Это **другая** учётная запись, чем `admin@openchoreo.dev`, заданная в `bootstrap.scripts.50-user-schema-and-users.yaml`. Изменить нужно обе. [Setup template](https://github.com/thunder-id/thunderid/blob/v1.0.1/install/helm/templates/setup-job.yaml), [bootstrap пользователя OpenChoreo](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/common/values-thunder.yaml).

`bootstrap.scripts` chart кладёт в ConfigMap, включая client secrets и credentials. Простая рандомизация строк сохраняет доступность секретов любому читателю ConfigMap. У bootstrap нет отдельного Secret-source key. Поддерживаемый обход: убрать секретные entries из `bootstrap.scripts`, создать Kubernetes Secret с bootstrap YAML и подключить его через `setup.extraVolumes`/`setup.extraVolumeMounts` к `/opt/thunderid/bootstrap/<filename>`. Сохранять файлы source values с секретами только под `0600`; лучше подавать Secret отдельно от Helm values, чтобы не дублировать его данные в release history. Внешний `declarativeResources.secret` существует, но это иной механизм с иной семантикой, его нельзя автоматически считать заменой bootstrap. [ConfigMap template](https://github.com/thunder-id/thunderid/blob/v1.0.1/install/helm/templates/bootstrap-configmap.yaml), [setup mounts](https://github.com/thunder-id/thunderid/blob/v1.0.1/install/helm/templates/setup-job.yaml), [values](https://github.com/thunder-id/thunderid/blob/v1.0.1/install/helm/values.yaml).

Backstage: включить `backstage.database.sqlite.persistence.enabled=true`; при необходимости задать `size`, `storageClassName`, `accessMode`. Для одиночного SQLite использовать одну реплику. [Backstage PVC](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/helm/openchoreo-control-plane/templates/backstage/pvc.yaml).

### Loopback host ports и внутренние маршруты

Для loopback-only профиля меняется прежняя рекомендация о mapping: у CP выставляется `gateway.httpPort=18080`, mapping `127.0.0.1:18080:18080`; публичные URL сохраняют `:18080`. Host Kubernetes API также ограничивается `kubeAPI.hostIP=127.0.0.1`. Остальные публикуемые ports получают явный префикс `127.0.0.1`. Изменение listener необходимо, поскольку DNS rewrite меняет имя/IP, но не порт. [k3d config format](https://k3d.io/stable/usage/configfile/), [CP Gateway listener](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/helm/openchoreo-control-plane/templates/gateway/gateway.yaml).

Вместо wildcard rewrite на Docker host нужны точные правила с `answer auto`: Console, API и Thunder имена → Service CP gateway в `openchoreo-control-plane`; observer/rca/finops имена → Service observability gateway в `openchoreo-observability-plane`, с сохранением их URL-port 11080. Имя Gateway в обоих namespaces — `gateway-default`; имя созданного kgateway Service следует подтвердить по реальному `kubectl get svc` перед фиксацией FQDN. Host header при DNS rewrite сохраняется, поэтому HTTPRoute продолжает выбирать нужный backend. [Gateway CP](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/helm/openchoreo-control-plane/templates/gateway/gateway.yaml), [Gateway OP](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/helm/openchoreo-observability-plane/templates/gateway/gateway.yaml), [kgateway Service template](https://github.com/kgateway-dev/kgateway/blob/v2.3.1/pkg/kgateway/helm/envoy/templates/service.yaml).

В `v1.3.3` ClusterDataPlane не содержит API server URL: взаимодействие обязательно идёт через `clusterAgent`, который использует `rest.InClusterConfig()`, если не передан kubeconfig. Комментарий `host.k3d.internal:6550` в k3d config не означает существование обязательного такого endpoint в DataPlane CR. Подстановка нового несуществующего поля будет неверной. [ClusterDataPlane schema](https://github.com/openchoreo/openchoreo/blob/v1.3.3/api/v1alpha1/clusterdataplane_types.go), [in-cluster client](https://github.com/openchoreo/openchoreo/blob/v1.3.3/cmd/cluster-agent/kubernetes.go).

Сборки требуют дополнительной адаптации: `publish-image-k3d.yaml` пушит в `host.k3d.internal:10082`, этот же image reference читает node containerd. После loopback-bind host registry port такой маршрут перестаёт быть доступным из pod/node. Нужно раздельно обеспечить push из workflow pod через registry Service и pull из containerd через доступный node endpoint/mirror; node resolver обычно не использует Kubernetes Service DNS. Возможный вариант для одиночного node — mirror registry reference на `http://127.0.0.1:10082`, если k3s ServiceLB действительно слушает этот порт внутри node; это гипотеза, требующая проверки `curl /v2/` из node и реального image pull. Workflow image reference должен оставаться согласован с mirror. [Publish template](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/workflow-templates/publish-image-k3d.yaml), [containerd mirror config](https://github.com/openchoreo/openchoreo/blob/v1.3.3/install/k3d/single-cluster/config.yaml).

Дополнительные ограничения безопасности исходного workflow: publisher запускается `privileged:true` и использует `--tls-verify=false`, registry допускает anonymous push при отсутствии secret. Поэтому выполнение произвольных пользовательских build scripts на таком host нельзя считать изолированным от host. Для текущего локального профиля это нужно явно документировать, ограничить доступ к cluster/workflows и не публиковать registry наружу; полноценное разделение недоверенных builds требует другой архитектуры исполнителей. [Publish template](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/workflow-templates/publish-image-k3d.yaml).

### Проверка конкретной реализации и OAuth secret в workflows namespaces

При review подготовленных `prepare-secure.py`, `bootstrap-openbao.py` и установщика обнаружено, что первоначально Secret `workload-publisher-oauth` создавался только в `openchoreo-workflow-plane`, тогда как реальные workflow pods запускаются в `workflows-${OpenChoreo namespace}`. Controller создаёт Namespace без специальных labels; встроенный `kubernetes.io/metadata.name` не позволяет prefix match через LabelSelector. Поэтому ClusterExternalSecret с selector по несуществующему label или по префиксу имени не решает задачу. [Workflow namespace](https://github.com/openchoreo/openchoreo/blob/v1.3.3/internal/pipeline/workflow/pipeline.go), [создание Namespace](https://github.com/openchoreo/openchoreo/blob/v1.3.3/internal/controller/workflowrun/run_engine.go).

Минимальное решение использует существующий `ClusterWorkflow.spec.resources`: добавить в каждый из четырёх builder ClusterWorkflows (dockerfile, paketo, gcp, ballerina) per-run ExternalSecret, а исходное значение хранить в OpenBao `secret/workload-publisher-oauth`, property `value`. Controller применяет эти resources до основного Argo Workflow и очищает их вместе с WorkflowRun, поэтому имя Secret должно включать WorkflowRun. [Применение resources](https://github.com/openchoreo/openchoreo/blob/v1.3.3/internal/controller/workflowrun/controller.go), [builder example](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/ci-workflows/dockerfile-builder.yaml).

```yaml
# Дополнительный элемент spec.resources в ClusterWorkflow:
- id: publisher-oauth
  template:
    apiVersion: external-secrets.io/v1
    kind: ExternalSecret
    metadata:
      name: ${metadata.workflowRunName}-publisher-oauth
      namespace: ${metadata.namespace}
    spec:
      refreshInterval: 1h
      secretStoreRef:
        kind: ClusterSecretStore
        name: ${workflowplane.secretStore}
      target:
        name: ${metadata.workflowRunName}-publisher-oauth
        creationPolicy: Owner
      data:
        - secretKey: client-secret
          remoteRef:
            key: workload-publisher-oauth
            property: value
```

Соответствующий env в `generate-workload-k3d.yaml` получает `secretKeyRef.name: '{{workflow.name}}-publisher-oauth'`, key `client-secret`. Это покрывает будущие namespaces при использовании этих builders, без копирования credential во все namespaces кластера. В upstream main Workflow metadata.name равен `${metadata.workflowRunName}`. Асинхронная синхронизация ESO может ненадолго удержать pod в ожидании Secret; kubelet повторяет разрешение ссылки. Для новых пользовательских builder definitions такой resource также должен входить в шаблон. [Builder Workflow name](https://github.com/openchoreo/openchoreo/blob/v1.3.3/samples/getting-started/ci-workflows/dockerfile-builder.yaml).

Дополнительные замечания review: повторный запуск исходного `prepare-secure.py` с уже очищенным `bootstrap.scripts={}` мог стереть сохранённый приватный bootstrap и mounts, поэтому подготовка должна явно поддерживать повторяемость или безопасно завершаться без изменения; повторное применение randomization к уже случайным clientSecret недопустимо. Также unseal key следует убрать из argv дочернего `bao operator unseal`. Это замечания к промежуточной реализации, их статус исправления нужно сверять с итоговыми файлами. Исходники review: [prepare-secure.py](/home/stanislavgrid/openchoreo/prepare-secure.py), [bootstrap-openbao.py](/home/stanislavgrid/openchoreo/bootstrap-openbao.py).

Вариант фактической сетевой реализации, выбранный основным агентом: публикация CP/DP/OP как на `127.0.0.1`, так и на gateway адрес выделенной Docker bridge `172.29.0.1`, registry — только на этом Docker gateway; это сохраняет исходный `host.k3d.internal` путь и устраняет необходимость rewrite прямо на Service. Такой профиль ограничивает bind адресами host loopback и Docker bridge, но его корректнее описывать именно так, а не как исключительно loopback. Доступность с других сетей зависит также от host routing/firewall. Фактические bindings нужно проверить через `docker inspect`/`ss`; registry push/pull проверить отдельно.

### Проверка пользовательского входа без браузера

ThunderID 1.0.1 содержит first-party integration helper, который проводит полный authorization-code flow обычными HTTP-запросами. Для существующего Backstage client использовать следующую последовательность; тело, assertion и токены не выводить в журналы. [Официальный helper](https://github.com/thunder-id/thunderid/blob/v1.0.1/tests/integration/testutils/oauth2_utils.go).

1. GET Thunder `/oauth2/authorize` с `response_type=code`, `client_id=openchoreo-backstage-client`, `redirect_uri=http://openchoreo.localhost:18080/api/auth/openchoreo-auth/handler/frame`, `scope=openid profile email groups`, случайным `state`. Автоматическое следование redirect выключено.
2. Из Location взять query-поля `authId` и `executionId`.
3. POST `/flow/execute` JSON `{executionId}` получает login prompt и `challengeToken`.
4. POST туда же JSON `{executionId,challengeToken,action,inputs:{username,password}}`. `action` взять из возвращённого `data.actions[].ref`, выбрав вход по credentials. Успех — `flowStatus=COMPLETE` и непустой `assertion`.
5. POST `/oauth2/auth/callback` JSON `{authId,assertion}` получает JSON `redirect_uri`; извлечь `code`, сверить `state`.
6. POST `/oauth2/token` form: `grant_type=authorization_code`, `client_id`, приватный `client_secret`, `code`, тот же `redirect_uri`. В bootstrap Backstage `pkceRequired=false`; при использовании PKCE передавать S256 challenge и соответствующий verifier.
7. Полученный user access token проверить read-only GET OpenChoreo API `/api/v1/namespaces` с Bearer. Эта проверка не подтверждает визуальное поведение Backstage UI, но проверяет пароль → Thunder → OAuth → API.

Схема callback/token определена в [OAuth API](https://github.com/thunder-id/thunderid/blob/v1.0.1/api/oauth2.yaml). Прямое начало `/flow/execute` через `applicationId` для backend/fullstack apps требует Flow-Secret; redirect initiation устраняет необходимость менять существующую application configuration. [Flow API](https://github.com/thunder-id/thunderid/blob/v1.0.1/api/flow-execution.yaml).

Старый `Admin@123` проверять в отдельном новом execution. HTTP 200 недостаточен для успеха: официальный negative credentials test ожидает `flowStatus=INCOMPLETE`, `type=VIEW`, непустой `error`, пустой `assertion`, поскольку flow разрешает повторную попытку. Terminal failure может иметь `ERROR`. Признак отклонения — отсутствие успешного assertion вместе с явной ошибкой credentials, а не транспортная ошибка. [Официальный negative/retry test](https://github.com/thunder-id/thunderid/blob/v1.0.1/tests/integration/flow/authentication/credentials_auth_test.go).
