"""Native developer starter/worker/scheduled quality-gate definitions."""
import copy
from pathlib import Path

import yaml

from deploy.render import UPSTREAM, document, component


def developer_types():
    result = []
    for filename, name, title in [('worker.yaml', 'ai-maintenance-worker', 'Authenticated Background Worker'),
                                  ('scheduled-task.yaml', 'rag-quality-check', 'Scheduled Retrieval Evaluation')]:
        definition = yaml.safe_load((UPSTREAM / 'samples/getting-started/component-types' / filename).read_text())
        definition['metadata'] = {'name': name, 'annotations': {'openchoreo.dev/display-name': title, 'openchoreo.dev/description': title + '; bounded resources, no credential literals'}}
        schema = definition['spec'].setdefault('parameters', {}).setdefault('openAPIV3Schema', {'type': 'object', 'properties': {}})
        schema.setdefault('properties', {})['secretName'] = {'type': 'string', 'default': 'ai-worker', 'enum': ['ai-worker']}
        env_schema = definition['spec']['environmentConfigs']['openAPIV3Schema']
        env_schema['properties']['resources']['default'] = {'requests': {'cpu': '25m', 'memory': '64Mi'}, 'limits': {'cpu': '500m', 'memory': '256Mi'}}
        if filename == 'worker.yaml':
            pod = next(x['template'] for x in definition['spec']['resources'] if x['id'] == 'deployment')['spec']['template']['spec']
        else:
            cron = next(x['template'] for x in definition['spec']['resources'] if x['id'] == 'cronjob')
            pod = cron['spec']['jobTemplate']['spec']['template']['spec']
            env_schema['properties']['schedule']['default'] = '0 */6 * * *'
            schema['properties']['backoffLimit']['default'] = 0
            schema['properties']['activeDeadlineSeconds']['default'] = 180
            schema['properties']['restartPolicy']['default'] = 'Never'
        pod['automountServiceAccountToken'] = False
        pod['securityContext'] = {'runAsUser': 10001, 'runAsGroup': 10001, 'runAsNonRoot': True, 'seccompProfile': {'type':'RuntimeDefault'}}
        pod['containers'][0]['securityContext'] = {'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}, 'readOnlyRootFilesystem':True}
        pod['containers'][0]['volumeMounts'] = '${dyn(configurations.toContainerVolumeMounts()) + [{"name":"temporary","mountPath":"/tmp"}]}'
        pod['volumes'] = '${dyn(configurations.toVolumes()) + [{"name":"temporary","emptyDir":{"sizeLimit":"128Mi"}}]}'
        pod['containers'][0]['envFrom'] = '${dyn(configurations.toContainerEnvFrom()) + [{"secretRef":{"name":parameters.secretName}}]}'
        result.append(definition)
    return result


def file_workload(objects, filename, source):
    workload = next(x for x in objects if x['kind'] == 'Workload')
    workload['spec']['container']['files'] = [{'key': filename, 'mountPath': '/demo', 'value': source}]
    return objects


def developer_components(image, workbench_url, version='1.0.0'):
    root = Path(__file__).resolve().parents[1]
    api_source = (root / 'content/templates/fastapi/main.py').read_text()
    api_source += '''\n\nimport os as _platform_os
@app.get("/version")
def platform_release_version():
    return {"version": _platform_os.environ.get("APP_VERSION", "1.0.0"), "environment": _platform_os.environ.get("APP_ENVIRONMENT", "development")}
'''
    result = file_workload(component('developer-hub', 'starter-api', 'python-inference-api', image,
        env={'APP_VERSION': version}, command=['uvicorn'], args=['main:app', '--app-dir', '/demo', '--host', '0.0.0.0', '--port', '8080'],
        title='FastAPI Starter', description='Working source template with OpenAPI, health checks and verified release promotion'), 'main.py', api_source)
    result += file_workload(component('developer-hub', 'web-starter', 'ai-web-application', image,
        parameters={'healthPath': '/'}, command=['python', '-m', 'http.server'], args=['8080', '--bind', '0.0.0.0', '--directory', '/demo'],
        title='Web Starter', description='Runnable web template served from the authored source'), 'index.html', (root / 'content/templates/web/index.html').read_text())
    worker = component('developer-hub', 'knowledge-monitor', 'ai-maintenance-worker', image,
        env={'WORKBENCH_URL': workbench_url, 'POLL_SECONDS': '60'}, command=['python', '-u', '/demo/worker.py'], title='Knowledge Monitor', description='Background worker polls actual platform state and writes structured operational logs')
    worker[1]['spec']['endpoints'] = {}
    worker[1]['spec']['dependencies'] = {'endpoints': [{'project': 'ai-lab', 'component': 'workbench', 'name': 'http', 'visibility': 'namespace', 'envBindings': {'address': 'WORKBENCH_URL'}}]}
    result += file_workload(worker, 'worker.py', (root / 'content/templates/worker/worker.py').read_text())
    scheduled = component('developer-hub', 'retrieval-quality', 'rag-quality-check', image,
        env={'WORKBENCH_URL': workbench_url}, command=['python', '/demo/evaluate.py'], title='Retrieval Quality Gate', description='Scheduled authenticated vector retrieval check every six hours; no overlap')
    scheduled[0]['spec']['componentType']['name'] = 'cronjob/rag-quality-check'
    scheduled[1]['spec']['endpoints'] = {}
    scheduled[1]['spec']['dependencies'] = {'endpoints': [{'project': 'ai-lab', 'component': 'workbench', 'name': 'http', 'visibility': 'namespace', 'envBindings': {'address': 'WORKBENCH_URL'}}]}
    result += file_workload(scheduled, 'evaluate.py', (Path(__file__).parent / 'evaluate.py').read_text())
    return result
