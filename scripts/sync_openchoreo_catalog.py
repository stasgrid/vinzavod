"""Synchronize catalog metadata for existing OpenChoreo software-factory resources."""
import json
from pathlib import Path
import subprocess

import yaml


ROOT = Path(__file__).resolve().parents[1]
KUBECTL = ['kubectl', '--context', 'k3d-openchoreo', '-n', 'default']
CATALOG = ROOT / 'deploy/k8s/factory-catalog.yaml'
SCHEMA = ROOT / 'examples/missing-documents/openapi.yaml'
ACCOUNTING = 'missing-documents-e7043e'


def objects(kind):
    output = subprocess.check_output([*KUBECTL, 'get', kind, '-o', 'json'])
    return json.loads(output)['items']


def metadata(title, description, domain, project, order_url=None):
    annotations = {'openchoreo.dev/display-name': title, 'openchoreo.dev/description': description}
    if order_url:
        annotations['factory.vinzavod.local/order-url'] = order_url
    return {'annotations': annotations, 'labels': {
        'app.kubernetes.io/part-of': project,
        'factory.vinzavod.local/domain': domain,
    }}


def patch(kind, obj, changes):
    meta = obj['metadata']
    subprocess.run([*KUBECTL, 'patch', kind, meta['name'], '--type=merge',
                    '-p', json.dumps(changes, ensure_ascii=False)], check=True)


def sync_metadata(kind, obj, desired):
    live = obj['metadata']
    if all(all(live.get(field, {}).get(k) == v for k, v in values.items())
           for field, values in desired.items()):
        return
    patch(kind, obj, {'metadata': {**desired, 'uid': live['uid']}})


def main():
    catalog = yaml.safe_load(CATALOG.read_text())
    project = catalog['project']
    name = project['name']
    project_obj = next(obj for obj in objects('project') if obj['metadata']['name'] == name)
    sync_metadata('project', project_obj, metadata(project['title'], project['description'], project['domain'], name))
    components = {}
    for obj in objects('component'):
        key = obj['metadata']['name']
        if obj['spec']['owner']['projectName'] != name or key not in catalog['components']:
            continue
        entry = catalog['components'][key]
        title = obj['metadata'].get('annotations', {}).get('openchoreo.dev/display-name', key)
        components[key] = (title, entry)
        sync_metadata('component', obj, metadata(title, entry['description'], entry['domain'], name, entry.get('orderUrl')))
    envs = catalog['projectEnvironments']
    for kind in ('workload', 'releasebinding', 'projectreleasebinding'):
        for obj in objects(kind):
            spec = obj['spec']
            if spec['owner']['projectName'] != name:
                continue
            env = spec.get('environment')
            if kind == 'projectreleasebinding':
                if env not in envs:
                    continue
                title = f"{project['title']} · {envs[env]}"
                description = f"Привязка проекта к среде {env}. OpenChoreo отражает здесь выделенное пространство и выпуск конфигурации проекта."
                desired = metadata(title, description, project['domain'], name)
            else:
                key = spec['owner']['componentName']
                if key not in components:
                    continue
                component_title, entry = components[key]
                if kind == 'releasebinding':
                    if env not in envs:
                        continue
                    title = f"{component_title} · {envs[env]}"
                    description = f"Выпуск приложения «{component_title}» в среде {env}. Поле releaseName указывает точную версию, условия Ready и ResourcesReady показывают состояние развёртывания."
                else:
                    title = component_title + ' · конфигурация приложения'
                    description = entry['description'] + ' В спецификации указаны образ контейнера и точки входа.'
                desired = metadata(title, description, entry['domain'], name, entry.get('orderUrl'))
            sync_metadata(kind, obj, desired)
            if kind == 'workload' and spec['owner']['componentName'] == ACCOUNTING:
                endpoint = spec['endpoints']['http']
                desired_endpoint = {'schema': {'type': 'openapi', 'content': SCHEMA.read_text()},
                                    'displayName': 'Сверка первичных документов'}
                if any(endpoint.get(k) != v for k, v in desired_endpoint.items()):
                    patch(kind, obj, {'metadata': {'uid': obj['metadata']['uid']},
                                      'spec': {'endpoints': {'http': desired_endpoint}}})


if __name__ == '__main__':
    main()
