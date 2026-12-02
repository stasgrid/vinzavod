"""Idempotent deployment helpers for the local, user-approved platform."""
import argparse
import json
import secrets
import shlex
import subprocess
import time
import base64
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from deploy import render
from deploy.workflows import training_workflow

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT.parent
PRIVATE = INSTALL / 'private'
KUBECTL = [str(Path.home() / '.local/bin/kubectl'), '--context', 'k3d-openchoreo']


def kube(*args, data=None):
    result = subprocess.run(KUBECTL + list(args), input=json.dumps(data) if data is not None else None, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip())
    return result.stdout


def get(kind, name=None, namespace='default'):
    return json.loads(kube('get', kind, *([name] if name else []), '-n', namespace, '-o', 'json'))


def apply(objects):
    if not objects:
        return
    print(kube('apply', '-f', '-', data={'apiVersion': 'v1', 'kind': 'List', 'items': objects}).strip(), flush=True)


def wait_ready(kind, name, namespace='default', timeout=300):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            item = get(kind, name, namespace)
        except RuntimeError as error:
            if 'not found' in str(error).lower():
                time.sleep(2)
                continue
            raise
        if any(c['type'] == 'Ready' and c['status'] == 'True' and c.get('observedGeneration', item['metadata']['generation']) == item['metadata']['generation'] for c in item.get('status', {}).get('conditions', [])):
            return item
        time.sleep(2)
    conditions = get(kind, name, namespace).get('status', {}).get('conditions', [])
    raise RuntimeError(f'{kind}/{name} not ready: {conditions}')


def credentials():
    target = PRIVATE / 'ai-platform.json'
    if target.exists():
        return json.loads(target.read_text())
    existing = kube('get', 'resource', 'vector-database', '-n', 'default', '--ignore-not-found', '-o', 'name')
    if existing.strip():
        raise RuntimeError('Existing platform database found but private/ai-platform.json is missing; restore credentials before continuing')
    data = {key: secrets.token_urlsafe(36) for key in ('POSTGRES_PASSWORD', 'APP_DB_PASSWORD', 'MLFLOW_DB_PASSWORD', 'PLATFORM_TOKEN', 'SESSION_SECRET', 'MLFLOW_ADMIN_PASSWORD', 'MLFLOW_TRACKING_PASSWORD', 'MLFLOW_FLASK_SERVER_SECRET_KEY')}
    data['MLFLOW_ADMIN_USERNAME'] = 'mladmin'
    data['MLFLOW_TRACKING_USERNAME'] = 'platform-trainer'
    with target.open('x') as file:
        target.chmod(0o600)
        json.dump(data, file, indent=2)
        file.write('\n')
    return data


def seed_secret(name, values):
    recovery = json.loads((PRIVATE / 'openbao-init.json').read_text())
    script = 'set -eu\nexport BAO_ADDR=http://127.0.0.1:8200\nexport BAO_TOKEN=' + shlex.quote(recovery['root_token'])
    script += '\nbao kv put secret/ai-platform/' + name + " - >/dev/null <<'PLATFORM_SECRET_JSON'\n"
    script += json.dumps(values) + '\nPLATFORM_SECRET_JSON\n'
    result = subprocess.run(KUBECTL + ['exec', '-i', '-n', 'openbao', 'openbao-0', '--', 'sh', '-s'], input=script, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError('OpenBao platform secret update failed: ' + result.stderr)


def environments():
    return {project: get('projectreleasebinding', project + '-development')['status']['namespace'] for project in render.PROJECTS}


def sync_secret(namespace, name, remote_key, keys):
    item = render.external_secret(name, remote_key, keys)
    item['metadata']['namespace'] = namespace
    apply([item])
    wait_ready('externalsecret', name, namespace)


def project_limits(namespace, project):
    limit = {'ai-lab': ('8', '7Gi'), 'ml-lab': ('5', '4Gi'), 'developer-hub': ('3', '2Gi')}[project]
    return {'apiVersion': 'v1', 'kind': 'ResourceQuota', 'metadata': {'name': 'platform-budget', 'namespace': namespace}, 'spec': {'hard': {'limits.cpu': limit[0], 'limits.memory': limit[1], 'pods': '25', 'persistentvolumeclaims': '8'}}}


def foundation():
    c = credentials()
    seed_secret('database', {key: c[key] for key in ('POSTGRES_PASSWORD', 'APP_DB_PASSWORD', 'MLFLOW_DB_PASSWORD')})
    apply(render.projects() + render.infrastructure_types() + render.component_types())
    for project in render.PROJECTS:
        for environment in render.ENVIRONMENTS:
            wait_ready('projectreleasebinding', project + '-' + environment)
    namespaces = environments()
    apply([project_limits(namespace, project) for project, namespace in namespaces.items()])
    definitions = render.resource('ai-lab', 'vector-database', 'ai-pgvector', {})
    definitions += render.resource('ai-lab', 'model-cache', 'ai-retained-volume', {'claimName': 'ollama-models', 'size': '10Gi'})
    definitions += render.resource('ml-lab', 'model-artifacts', 'ai-retained-volume', {'claimName': 'mlflow-artifacts', 'size': '4Gi'})
    apply(definitions)
    for name in ('vector-database', 'model-cache', 'model-artifacts'):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            release = get('resource', name).get('status', {}).get('latestRelease', {}).get('name')
            if release:
                break
            time.sleep(1)
        else:
            raise RuntimeError(f'No resource release for {name}')
        kube('patch', 'resourcereleasebinding', name + '-development', '-n', 'default', '--type=merge', '-p', json.dumps({'spec': {'resourceRelease': release}}))
    db = wait_ready('resourcereleasebinding', 'vector-database-development')
    host = next(output['value'] for output in db['status']['outputs'] if output['name'] == 'host')
    output = ROOT / 'generated/runtime.json'
    data = json.loads(output.read_text()) if output.exists() else {}
    data.update({'namespaces': namespaces, 'database_host': host})
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(data, indent=2) + '\n')
    print('Foundation ready; database retained and application roles initialized.', flush=True)


def model_runtime():
    image = 'ollama/ollama:0.40.16'
    definition = render.runtime_components({'ollama': image, 'mlflow': 'unused', 'workbench': 'unused'}, 'unused')[:2]
    apply(definition)
    print('Ollama component submitted; monitor its deployment and load allowlisted models.', flush=True)


def configure_runtime_secrets():
    if (ROOT/'generated/runtime.json').exists() and json.loads((ROOT/'generated/runtime.json').read_text()).get('auth_mode')=='oidc':
        raise RuntimeError('Internal identity profile active; use python -m deploy.internal runtime-identity to preserve SSO and worker scopes')
    runtime = json.loads((ROOT / 'generated/runtime.json').read_text())
    c = credentials()
    ns = runtime['namespaces']
    host = runtime['database_host']
    mlflow_url = f'http://mlflow.{ns["ml-lab"]}.svc.cluster.local:5000'
    workbench = {key: c[key] for key in ('PLATFORM_TOKEN', 'SESSION_SECRET', 'MLFLOW_TRACKING_USERNAME', 'MLFLOW_TRACKING_PASSWORD')}
    workbench.update({'DATABASE_URL': f'postgresql://workbench:{c["APP_DB_PASSWORD"]}@{host}:5432/workbench',
                      'OLLAMA_URL': f'http://ollama.{ns["ai-lab"]}.svc.cluster.local:11434', 'MLFLOW_TRACKING_URI': mlflow_url})
    mlflow = {key: c[key] for key in ('MLFLOW_ADMIN_USERNAME', 'MLFLOW_ADMIN_PASSWORD', 'MLFLOW_FLASK_SERVER_SECRET_KEY')}
    mlflow.update({'MLFLOW_BACKEND_STORE_URI': f'postgresql+psycopg://mlflow:{c["MLFLOW_DB_PASSWORD"]}@{host}:5432/mlflow',
                   'MLFLOW_AUTH_DATABASE_URI': f'postgresql+psycopg://mlflow:{c["MLFLOW_DB_PASSWORD"]}@{host}:5432/mlflow_auth'})
    seed_secret('workbench', workbench)
    seed_secret('mlflow', mlflow)
    sync_secret(ns['ai-lab'], 'ai-workbench', 'ai-platform/workbench', list(workbench))
    sync_secret(ns['ml-lab'], 'ai-serving', 'ai-platform/workbench', ['PLATFORM_TOKEN', 'SESSION_SECRET', 'MLFLOW_TRACKING_URI', 'MLFLOW_TRACKING_USERNAME', 'MLFLOW_TRACKING_PASSWORD'])
    sync_secret(ns['ml-lab'], 'ai-mlflow', 'ai-platform/mlflow', list(mlflow))
    sync_secret('workflows-default', 'ai-training', 'ai-platform/workbench', ['MLFLOW_TRACKING_URI', 'MLFLOW_TRACKING_USERNAME', 'MLFLOW_TRACKING_PASSWORD'])
    apply(network_policies(ns))
    runtime['mlflow_url'] = mlflow_url
    (ROOT / 'generated/runtime.json').write_text(json.dumps(runtime, indent=2) + '\n')
    print('Private runtime settings synchronized through OpenBao/ESO.', flush=True)


def network_policies(namespaces):
    def source(names):
        return [{'namespaceSelector': {'matchExpressions': [{'key': 'kubernetes.io/metadata.name', 'operator': 'In', 'values': names}]}}]
    def policy(name, namespace, selector, allowed, ports):
        return {'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy', 'metadata': {'name': name, 'namespace': namespace},
                'spec': {'podSelector': {'matchLabels': selector}, 'policyTypes': ['Ingress'],
                         'ingress': [{'from': source(allowed), 'ports': [{'protocol': 'TCP', 'port': port} for port in ports]}]}}
    ai, ml = namespaces['ai-lab'], namespaces['ml-lab']
    return [policy('restrict-vector-database', ai, {'app.kubernetes.io/name': 'vector-database'}, [ai, ml], [5432]),
            policy('restrict-local-models', ai, {'openchoreo.dev/component': 'ollama'}, [ai], [11434]),
            policy('restrict-mlflow', ml, {'openchoreo.dev/component': 'mlflow'}, [ai, ml, 'workflows-default', 'openchoreo-data-plane'], [5000])]


def component_url(name, namespace):
    routes = get('httproute', namespace=namespace)['items']
    route = next(x for x in routes if x['metadata'].get('labels', {}).get('openchoreo.dev/component') == name)
    return 'http://' + route['spec']['hostnames'][0] + ':19080'


def bootstrap_mlflow():
    runtime = json.loads((ROOT / 'generated/runtime.json').read_text())
    c = credentials()
    url = component_url('mlflow', runtime['namespaces']['ml-lab'])
    authorization = base64.b64encode((c['MLFLOW_ADMIN_USERNAME'] + ':' + c['MLFLOW_ADMIN_PASSWORD']).encode()).decode()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def request(path, data=None, *, existing_ok=False):
        headers = {'Authorization': 'Basic ' + authorization}
        if data is not None:
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(url + path, data=json.dumps(data).encode() if data is not None else None, headers=headers)
        try:
            with opener.open(req, timeout=20) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as error:
            if existing_ok and error.code in (400, 409):
                try:
                    details = json.loads(error.read())
                except (ValueError, UnicodeDecodeError):
                    details = {}
                if details.get('error_code') == 'RESOURCE_ALREADY_EXISTS':
                    return None
            raise RuntimeError(f'MLflow bootstrap HTTP {error.code} at {path}') from None
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        try:
            with opener.open(url + '/health', timeout=5) as response:
                if response.status == 200:
                    break
        except (OSError, urllib.error.URLError):
            time.sleep(3)
    else:
        raise RuntimeError('MLflow did not become healthy')
    request('/api/2.0/mlflow/users/create', {'username': c['MLFLOW_TRACKING_USERNAME'], 'password': c['MLFLOW_TRACKING_PASSWORD']}, existing_ok=True)
    experiment = request('/api/2.0/mlflow/experiments/create', {'name': 'platform-iris'}, existing_ok=True)
    if experiment is None:
        experiment = request('/api/2.0/mlflow/experiments/get-by-name?' + urllib.parse.urlencode({'experiment_name': 'platform-iris'}))['experiment']
    experiment_id = experiment['experiment_id']
    request('/api/3.0/mlflow/users/permissions/grant', {'resource_type': 'experiment', 'resource_id': experiment_id, 'username': c['MLFLOW_TRACKING_USERNAME'], 'permission': 'MANAGE'})
    request('/api/2.0/mlflow/registered-models/create', {'name': 'iris-classifier'}, existing_ok=True)
    request('/api/3.0/mlflow/users/permissions/grant', {'resource_type': 'registered_model', 'resource_id': 'iris-classifier', 'username': c['MLFLOW_TRACKING_USERNAME'], 'permission': 'MANAGE'})
    runtime['mlflow_public_url'] = url
    (ROOT / 'generated/runtime.json').write_text(json.dumps(runtime, indent=2) + '\n')
    print('MLflow ready; restricted training identity authorized only for platform experiment and model.', flush=True)


def deploy_runtime(image=None):
    runtime = json.loads((ROOT / 'generated/runtime.json').read_text())
    image = image or runtime.get('application_image')
    if not image:
        raise RuntimeError('Provide --image with the built and published application image')
    images = {'ollama': 'ollama/ollama:0.40.16', 'mlflow': image, 'workbench': image}
    apply(render.component_types())
    apply([training_workflow(image)])
    apply(render.runtime_components(images, runtime['mlflow_url'], auth_mode=runtime.get('auth_mode','token')))
    for name in ('ollama', 'mlflow', 'workbench', 'model-serving'):
        wait_ready('releasebinding', name + '-development', timeout=600)
    runtime['application_image'] = image
    runtime['workbench_native_url'] = component_url('workbench', runtime['namespaces']['ai-lab'])
    runtime['workbench_url'] = runtime.get('workbench_url', runtime['workbench_native_url'])
    runtime['prediction_url'] = component_url('model-serving', runtime['namespaces']['ml-lab'])
    runtime['mlflow_public_url'] = ('https://mlflow.platform.localhost:18443' if runtime.get('auth_mode')=='oidc'
                                    else component_url('mlflow', runtime['namespaces']['ml-lab']))
    links = {'console_url': runtime.get('console_url','http://openchoreo.localhost:18080'), 'mlflow_url': runtime['mlflow_public_url'],
             'prediction_url': runtime['prediction_url'], 'developer_api_url': runtime.get('developer_api_url', ''), 'source_path': str(ROOT)}
    workload = get('workload', 'workbench')
    workload['spec']['container']['files'] = [{'key': 'platform.json', 'mountPath': '/app/services/workbench/static', 'value': json.dumps(links)}]
    kube('patch', 'workload', 'workbench', '-n', 'default', '--type=merge', '-p', json.dumps({'spec': {'container': workload['spec']['container']}}))
    wait_ready('releasebinding', 'workbench-development', timeout=300)
    (ROOT / 'generated/runtime.json').write_text(json.dumps(runtime, indent=2) + '\n')
    print('Runtime ready:', runtime['workbench_url'], flush=True)


def deploy_developer(image=None):
    from deploy.developer import developer_types, developer_components
    runtime = json.loads((ROOT / 'generated/runtime.json').read_text())
    image = image or runtime['application_image']
    namespace = runtime['namespaces']['developer-hub']
    sync_secret(namespace, 'ai-worker', 'ai-platform/worker' if runtime.get('auth_mode')=='oidc' else 'ai-platform/workbench', ['PLATFORM_TOKEN'])
    workbench_internal = f'http://workbench.{runtime["namespaces"]["ai-lab"]}.svc.cluster.local:8080'
    apply(render.component_types() + developer_types())
    apply(developer_components(image, workbench_internal, version=runtime.get('starter_version', '1.0.0')))
    for name in ('starter-api', 'web-starter'):
        bind_component(name, 'development', small=True)
    for name in ('starter-api', 'web-starter', 'knowledge-monitor', 'retrieval-quality'):
        wait_ready('releasebinding', name + '-development', timeout=300)
    runtime['developer_api_url'] = component_url('starter-api', namespace)
    runtime['web_starter_url'] = component_url('web-starter', namespace)
    (ROOT / 'generated/runtime.json').write_text(json.dumps(runtime, indent=2) + '\n')
    apply(service_monitors(runtime['namespaces']) + monitoring_policies(runtime['namespaces']))
    print('Developer starter API ready:', runtime['developer_api_url'], flush=True)


def bind_component(name, environment, *, release=None, small=False):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        component = get('component', name)
        latest = component.get('status', {}).get('latestRelease', {}).get('name')
        if latest:
            break
        time.sleep(1)
    else:
        raise RuntimeError(f'No component release for {name}')
    spec = {'owner': {'projectName': component['spec']['owner']['projectName'], 'componentName': name},
            'environment': environment, 'releaseName': release or latest}
    if small:
        spec['componentTypeEnvironmentConfigs'] = {'resources': {'requests': {'cpu': '25m', 'memory': '64Mi'}, 'limits': {'cpu': '500m', 'memory': '256Mi'}}}
    apply([render.document('ReleaseBinding', name + '-' + environment, spec)])
    return wait_ready('releasebinding', name + '-' + environment, timeout=300)


def monitoring_policies(namespaces):
    return [{'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy',
             'metadata': {'name': component + '-prometheus', 'namespace': namespaces[project]},
             'spec': {'podSelector': {'matchLabels': {'openchoreo.dev/component': component}},
                      'policyTypes': ['Ingress'], 'ingress': [{'from': [{
                          'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'openchoreo-observability-plane'}},
                          'podSelector': {'matchLabels': {'app.kubernetes.io/name': 'prometheus', 'prometheus': 'openchoreo-observability'}}
                      }], 'ports': [{'protocol': 'TCP', 'port': 8080}]}]}}
            for project, component in [('ai-lab', 'workbench'), ('ml-lab', 'model-serving')]]


def service_monitors(namespaces):
    return [{'apiVersion': 'monitoring.coreos.com/v1', 'kind': 'ServiceMonitor',
             'metadata': {'name': component + '-application', 'namespace': namespaces[project]},
             'spec': {'selector': {'matchLabels': {'openchoreo.dev/component': component}},
                      'endpoints': [{'port': 'http', 'path': '/metrics', 'interval': '30s'}]}}
            for project, component in [('ai-lab', 'workbench'), ('ml-lab', 'model-serving')]]


def configure_entrypoint():
    runtime = json.loads((ROOT / 'generated/runtime.json').read_text())
    namespace = runtime['namespaces']['ai-lab']
    route = next(item for item in get('httproute', namespace=namespace)['items']
                 if item['metadata'].get('labels', {}).get('openchoreo.dev/component') == 'workbench')
    spec = dict(route['spec'], hostnames=['ai.localhost'])
    apply([{'apiVersion': route['apiVersion'], 'kind': 'HTTPRoute',
            'metadata': {'name': 'ai-forge-home', 'namespace': namespace,
                         'labels': {'app.kubernetes.io/part-of': 'ai-forge'}}, 'spec': spec}])
    runtime['workbench_native_url'] = component_url('workbench', namespace)
    runtime['workbench_url'] = 'http://ai.localhost:19080'
    (ROOT / 'generated/runtime.json').write_text(json.dumps(runtime, indent=2) + '\n')
    print('Local entry point:', runtime['workbench_url'])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('phase', choices=['foundation', 'models', 'secrets', 'mlflow-auth', 'runtime', 'developer', 'entrypoint'])
    parser.add_argument('--image')
    args = parser.parse_args()
    if args.phase in ('runtime', 'developer'):
        {'runtime': deploy_runtime, 'developer': deploy_developer}[args.phase](args.image)
    else:
        {'foundation': foundation, 'models': model_runtime, 'secrets': configure_runtime_secrets, 'mlflow-auth': bootstrap_mlflow, 'entrypoint': configure_entrypoint}[args.phase]()


if __name__ == '__main__':
    main()
