# OpenChoreo 1.3.3

В каталоге собраны установка k3d, настройки control plane, наблюдаемость, OpenBao и Thunder. Исходники релиза закреплены в подмодуле [upstream](https://github.com/openchoreo/openchoreo/tree/5336791f421b3efb79603b09b8ce0c98e8ef077d). Каталог [platform](platform) содержит код внутренней AI/ML-платформы, шаблоны приложений, тесты и руководство эксплуатации.

## Подготовить установку в новой копии репозитория

Понадобятся Git, Bash, GNU tar, Python 3 и PyYAML. Следующие команды выполняются из корня репозитория и подготавливают файлы для новой установки. Для существующего кластера используйте [инструкцию эксплуатации](platform/docs/production/OPERATIONS.md).

```bash
git submodule update --init --depth 1 -- infra/openchoreo/upstream
cd infra/openchoreo
(
  set -euo pipefail
  umask 077
  mkdir openchoreo-1.3.3 private
  git -C upstream archive HEAD | tar -xf - -C openchoreo-1.3.3
  python3 prepare-secure.py
  cp -a overlays/install overlays/samples openchoreo-1.3.3/
)
```

Сценарий генерирует новые учётные данные в `private/`. Рабочий установщик — `openchoreo-1.3.3/install/k3d/k3d-install.sh`. Проверьте адрес шлюза Docker в `install/k3d/single-cluster/config.yaml` внутри подготовленного дерева. Профиль исходного стенда использует `172.29.0.1`, контекст `k3d-openchoreo` и инструменты в `~/.local/bin`. Для установки нужны Docker, k3d, kubectl и Helm.

```bash
bash openchoreo-1.3.3/install/k3d/k3d-install.sh --help
```

[Эксплуатация исходной машины](OPERATIONS.md) · [Внутренняя платформа и SSO](platform/docs/production/OPERATIONS.md) · [Демопроект для готового кластера](../demo-openchoreo/)
