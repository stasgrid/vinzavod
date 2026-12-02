"""Render public OpenChoreo definitions; credentials are resolved by ESO on the data plane."""
import copy
from pathlib import Path

import yaml

UPSTREAM = Path(__file__).resolve().parents[2] / 'openchoreo-1.3.3'
API = 'openchoreo.dev/v1alpha1'
NAMESPACE = 'default'
ENVIRONMENTS = ('development', 'staging', 'production')
PROJECTS = {
    'ai-lab': ('AI Lab', 'Локальные языковые модели, документы и поиск с источниками'),
    'ml-lab': ('ML Lab', 'Эксперименты, обучение, версии моделей и API предсказаний'),
    'developer-hub': ('Developer Hub', 'Шаблоны приложений, сборки, документация и операции'),
}


def document(kind, name, spec, *, namespace=NAMESPACE, description=None, title=None):
    metadata = {'name': name}
    if namespace:
        metadata['namespace'] = namespace
    if description or title:
        metadata['annotations'] = {}
        if description:
            metadata['annotations']['openchoreo.dev/description'] = description
        if title:
            metadata['annotations']['openchoreo.dev/display-name'] = title
    return {'apiVersion': API, 'kind': kind, 'metadata': metadata, 'spec': spec}


def projects():
    result = []
    for name, (title, description) in PROJECTS.items():
        result.append(document('Project', name, {'deploymentPipelineRef': {'name': 'default'}, 'type': {'kind': 'ClusterProjectType', 'name': 'default'}}, title=title, description=description))
        for environment in ENVIRONMENTS:
            result.append(document('ProjectReleaseBinding', f'{name}-{environment}', {'owner': {'projectName': name}, 'environment': environment}))
    return result


def external_secret(name, remote_key, keys):
    return {'apiVersion': 'external-secrets.io/v1', 'kind': 'ExternalSecret',
            'metadata': {'name': name, 'namespace': '${metadata.namespace}'},
            'spec': {'refreshInterval': '1h', 'secretStoreRef': {'kind': 'ClusterSecretStore', 'name': 'default'},
                     'target': {'name': name, 'creationPolicy': 'Orphan'},
                     'data': [{'secretKey': key, 'remoteRef': {'key': remote_key, 'property': key}} for key in keys]}}


PG_INIT = '''#!/bin/bash
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username postgres --dbname postgres \\
  --set=app_password="$APP_DB_PASSWORD" --set=ml_password="$MLFLOW_DB_PASSWORD" <<'SQL'
CREATE ROLE workbench LOGIN PASSWORD :'app_password';
CREATE DATABASE workbench OWNER workbench;
CREATE ROLE mlflow LOGIN PASSWORD :'ml_password';
CREATE DATABASE mlflow OWNER mlflow;
CREATE DATABASE mlflow_auth OWNER mlflow;
\\connect workbench
CREATE EXTENSION IF NOT EXISTS vector;
ALTER SCHEMA public OWNER TO workbench;
\\connect mlflow
ALTER SCHEMA public OWNER TO mlflow;
\\connect mlflow_auth
ALTER SCHEMA public OWNER TO mlflow;
SQL
'''


def infrastructure_types():
    labels = {'app.kubernetes.io/name': 'vector-database', 'app.kubernetes.io/part-of': 'ai-ml-platform'}
    meta = {'name': '${metadata.name}', 'namespace': '${metadata.namespace}', 'labels': '${metadata.labels}'}
    def env_secret(key):
        return {'name': key, 'valueFrom': {'secretKeyRef': {'name': 'ai-database-credentials', 'key': key}}}
    pg = document('ClusterResourceType', 'ai-pgvector', {
        'retainPolicy': 'Retain',
        'parameters': {'openAPIV3Schema': {'type': 'object', 'properties': {'image': {'type': 'string', 'default': 'pgvector/pgvector:0.8.7-pg16'}}}},
        'outputs': [{'name': 'host', 'value': '${metadata.name + "." + metadata.namespace + ".svc.cluster.local"}'}, {'name': 'port', 'value': '5432'}],
        'resources': [
            {'id': 'credentials', 'template': external_secret('ai-database-credentials', 'ai-platform/database', ['POSTGRES_PASSWORD', 'APP_DB_PASSWORD', 'MLFLOW_DB_PASSWORD'])},
            {'id': 'init', 'template': {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {**meta, 'name': '${metadata.name}-init'}, 'data': {'01-init.sh': PG_INIT}}},
            {'id': 'service', 'template': {'apiVersion': 'v1', 'kind': 'Service', 'metadata': meta, 'spec': {'type': 'ClusterIP', 'selector': labels, 'ports': [{'name': 'postgres', 'port': 5432, 'targetPort': 5432}]}}},
            {'id': 'database', 'readyWhen': '${has(applied.database.status.readyReplicas) && applied.database.status.readyReplicas == 1}', 'template': {
                'apiVersion': 'apps/v1', 'kind': 'StatefulSet', 'metadata': meta,
                'spec': {'replicas': 1, 'serviceName': '${metadata.name}', 'selector': {'matchLabels': labels},
                         'persistentVolumeClaimRetentionPolicy': {'whenDeleted': 'Retain', 'whenScaled': 'Retain'},
                         'volumeClaimTemplates': [{'metadata': {'name': 'data'}, 'spec': {'accessModes': ['ReadWriteOnce'], 'resources': {'requests': {'storage': '6Gi'}}}}],
                         'template': {'metadata': {'labels': labels}, 'spec': {
                             'automountServiceAccountToken': False, 'securityContext': {'runAsUser': 999, 'runAsGroup': 999, 'fsGroup': 999, 'runAsNonRoot': True, 'seccompProfile': {'type': 'RuntimeDefault'}},
                             'containers': [{'name': 'postgres', 'image': '${parameters.image}',
                                 'securityContext': {'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}, 'readOnlyRootFilesystem': True},
                                 'resources': {'requests': {'cpu': '100m', 'memory': '256Mi'}, 'limits': {'cpu': '1500m', 'memory': '768Mi'}},
                                 'env': [{'name': 'POSTGRES_USER', 'value': 'postgres'}, env_secret('POSTGRES_PASSWORD'), env_secret('APP_DB_PASSWORD'), env_secret('MLFLOW_DB_PASSWORD'), {'name': 'PGDATA', 'value': '/var/lib/postgresql/data/pgdata'}],
                                 'ports': [{'containerPort': 5432}],
                                 'readinessProbe': {'exec': {'command': ['pg_isready', '-U', 'postgres']}, 'initialDelaySeconds': 10, 'periodSeconds': 5},
                                 'startupProbe': {'exec': {'command': ['pg_isready', '-U', 'postgres']}, 'failureThreshold': 60, 'periodSeconds': 5},
                                 'volumeMounts': [{'name':'temporary','mountPath':'/tmp'}, {'name':'socket','mountPath':'/var/run/postgresql'}, {'name': 'data', 'mountPath': '/var/lib/postgresql/data'}, {'name': 'init', 'mountPath': '/docker-entrypoint-initdb.d', 'readOnly': True}]}],
                             'volumes': [{'name':'temporary','emptyDir':{'sizeLimit':'128Mi'}}, {'name':'socket','emptyDir':{'sizeLimit':'16Mi'}}, {'name': 'init', 'configMap': {'name': '${metadata.name}-init', 'defaultMode': 365}}],
                         }}}
            }},
        ],
    }, namespace=None, title='AI Vector Database', description='PostgreSQL16/pgvector; retained storage, separate restricted application users, no demo accounts')
    volume = document('ClusterResourceType', 'ai-retained-volume', {
        'retainPolicy': 'Retain',
        'parameters': {'openAPIV3Schema': {'type': 'object', 'required': ['claimName'], 'properties': {'claimName': {'type': 'string'}, 'size': {'type': 'string', 'default': '4Gi'}}}},
        'outputs': [{'name': 'claimName', 'value': '${parameters.claimName}'}],
        'resources': [{'id': 'volume', 'template': {'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim', 'metadata': {**meta, 'name': '${parameters.claimName}'}, 'spec': {'accessModes': ['ReadWriteOnce'], 'resources': {'requests': {'storage': '${parameters.size}'}}}}}],
    }, namespace=None, description='Retained persistent storage for model cache and ML artifacts')
    return [pg, volume]


def component_types():
    base = yaml.safe_load((UPSTREAM / 'samples/getting-started/component-types/webapp.yaml').read_text())
    types = []
    for name, title, description in [
        ('ai-web-application', 'AI Workbench', 'Authenticated web application with API, local models and persistent dependencies'),
        ('python-inference-api', 'Python Inference API', 'FastAPI service with health probes, metrics and model registry dependency'),
        ('ml-tracking-service', 'ML Tracking Service', 'Authenticated MLflow with persistent artifact storage'),
        ('local-model-runtime', 'Local Model Runtime', 'CPU-only local chat and embedding runtime, no external exposure'),
    ]:
        c = copy.deepcopy(base)
        c['metadata'] = {'name': name, 'annotations': {'openchoreo.dev/display-name': title, 'openchoreo.dev/description': description}}
        cpu_limit, memory_limit = {'local-model-runtime': ('4', '3Gi'), 'ml-tracking-service': ('1500m', '1Gi'), 'ai-web-application': ('2', '1536Mi'), 'python-inference-api': ('1', '768Mi')}[name]
        c['spec']['environmentConfigs']['openAPIV3Schema']['properties']['resources']['default'] = {'requests': {'cpu': '100m', 'memory': '256Mi'}, 'limits': {'cpu': cpu_limit, 'memory': memory_limit}}
        if name == 'python-inference-api':
            c['spec']['allowedWorkflows'].append({'kind': 'ClusterWorkflow', 'name': 'ml-train-evaluate'})
        c['spec']['parameters'] = {'openAPIV3Schema': {'type': 'object', 'properties': {
            'secretName': {'type': 'string', 'default': ''}, 'claimName': {'type': 'string', 'default': ''},
            'mountPath': {'type': 'string', 'default': '/data'}, 'healthPath': {'type': 'string', 'default': '/health'},
            'healthPort': {'type': 'integer', 'default': 8080}, 'runAsUser': {'type': 'integer', 'default': 10001, 'minimum': 1},
        }}}
        allowed_secret = {'ai-web-application': 'ai-workbench', 'python-inference-api': 'ai-serving', 'ml-tracking-service': 'ai-mlflow', 'local-model-runtime': ''}[name]
        c['spec']['parameters']['openAPIV3Schema']['properties']['secretName']['enum'] = list(dict.fromkeys(['', allowed_secret]))
        deployment = next(x['template'] for x in c['spec']['resources'] if x['id'] == 'deployment')
        pod = deployment['spec']['template']['spec']
        pod['automountServiceAccountToken'] = False
        pod['securityContext'] = {'runAsUser': '${parameters.runAsUser}', 'runAsGroup': '${parameters.runAsUser}', 'fsGroup': '${parameters.runAsUser}', 'runAsNonRoot': True, 'seccompProfile': {'type': 'RuntimeDefault'}}
        deployment['spec']['strategy'] = {'type': 'Recreate'}
        container = pod['containers'][0]
        container['securityContext'] = {'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}, 'readOnlyRootFilesystem': True}
        container['env'] = '${dyn(dependencies.toContainerEnvs()) + [{"name":"APP_ENVIRONMENT","value":metadata.environmentName}]}'
        container['envFrom'] = '${dyn(configurations.toContainerEnvFrom()) + (parameters.secretName != "" ? [{"secretRef": {"name": parameters.secretName}}] : [])}'
        container['volumeMounts'] = '${dyn(configurations.toContainerVolumeMounts() + dependencies.toContainerVolumeMounts()) + [{"name":"temporary","mountPath":"/tmp"}] + (parameters.claimName != "" ? [{"name":"persistent", "mountPath":parameters.mountPath}] : [])}'
        pod['volumes'] = '${dyn(configurations.toVolumes() + dependencies.toVolumes()) + [{"name":"temporary","emptyDir":{"sizeLimit":"512Mi"}}] + (parameters.claimName != "" ? [{"name":"persistent", "persistentVolumeClaim":{"claimName":parameters.claimName}}] : [])}'
        container['readinessProbe'] = {'httpGet': {'path': '${parameters.healthPath}', 'port': '${parameters.healthPort}'}, 'periodSeconds': 10, 'timeoutSeconds': 5}
        container['livenessProbe'] = {'httpGet': {'path': '${parameters.healthPath}', 'port': '${parameters.healthPort}'}, 'periodSeconds': 20, 'timeoutSeconds': 5, 'failureThreshold': 6}
        container['startupProbe'] = {'httpGet': {'path': '${parameters.healthPath}', 'port': '${parameters.healthPort}'}, 'periodSeconds': 5, 'timeoutSeconds': 5, 'failureThreshold': 90}
        if name == 'local-model-runtime':
            c['spec']['validations'] = []
        types.append(c)
    return types


def resource(project, name, resource_type, parameters):
    return [document('Resource', name, {'owner': {'projectName': project}, 'type': {'kind': 'ClusterResourceType', 'name': resource_type}, 'parameters': parameters}, title=name.replace('-', ' ').title()),
            document('ResourceReleaseBinding', name + '-development', {'owner': {'projectName': project, 'resourceName': name}, 'environment': 'development', 'retainPolicy': 'Retain'})]


def component(project, name, component_type, image, *, env=None, parameters=None, port=8080, external=True, command=None, args=None, title=None, description=None):
    spec = {'owner': {'projectName': project}, 'autoDeploy': True, 'componentType': {'kind': 'ClusterComponentType', 'name': 'deployment/' + component_type}, 'parameters': parameters or {}}
    if name == 'model-serving':
        spec['workflow'] = {'kind': 'ClusterWorkflow', 'name': 'ml-train-evaluate', 'parameters': {'seed': 42, 'nEstimators': 50}}
    container = {'image': image, 'env': [{'key': key, 'value': str(value)} for key, value in (env or {}).items()]}
    if command:
        container['command'] = command
    if args:
        container['args'] = args
    workload = {'owner': {'componentName': name, 'projectName': project}, 'container': container, 'endpoints': {'http': {'type': 'HTTP', 'port': port, 'visibility': ['external'] if external else ['project']}}}
    return [document('Component', name, spec, title=title or name.replace('-', ' ').title(), description=description), document('Workload', name, workload)]


def runtime_components(images, mlflow_url, auth_mode="token"):
    common = {'MLFLOW_TRACKING_URI': mlflow_url, 'CHAT_MODEL': 'qwen3:0.6b', 'EMBED_MODEL': 'qwen3-embedding:0.6b', 'EMBED_DIM': '1024'}
    manifests = []
    manifests += component('ai-lab', 'ollama', 'local-model-runtime', images['ollama'], port=11434, external=False,
                          env={'HOME': '/models', 'OLLAMA_HOST': '0.0.0.0:11434', 'OLLAMA_NO_CLOUD': '1', 'OLLAMA_MODELS': '/models', 'OLLAMA_MAX_LOADED_MODELS': '1', 'OLLAMA_NUM_PARALLEL': '1', 'OLLAMA_CONTEXT_LENGTH': '2048', 'OLLAMA_KEEP_ALIVE': '2m'},
                          parameters={'claimName': 'ollama-models', 'mountPath': '/models', 'healthPath': '/', 'healthPort': 11434}, description='Local-only CPU inference; allowlisted chat and embedding models')
    manifests += component('ml-lab', 'mlflow', 'ml-tracking-service', images['mlflow'], port=5000,
                          parameters={'secretName': 'ai-mlflow', 'claimName': 'mlflow-artifacts', 'mountPath': '/mlartifacts', 'healthPort': 5000}, command=['python', '/config/mlflow-entrypoint.py'], description='Experiment tracking, model versions and persistent artifacts; authenticated access')
    mlflow_workload = next(x for x in manifests if x['kind'] == 'Workload' and x['metadata']['name'] == 'mlflow')
    mlflow_workload['spec']['container']['files'] = [{'key': 'mlflow-entrypoint.py', 'mountPath': '/config', 'value': (Path(__file__).parent / 'mlflow_entrypoint.py').read_text()}]
    manifests += component('ai-lab', 'workbench', 'ai-web-application', images['workbench'], env=common,
                          parameters={'secretName': 'ai-workbench'}, description='Document upload, true vector search, cited chat, experiments and developer guides')
    manifests += component('ml-lab', 'model-serving', 'python-inference-api', images['workbench'], env=common,
                          parameters={'secretName': 'ai-serving'}, command=['uvicorn'], args=['workbench.serving:app', '--host', '0.0.0.0', '--port', '8080'], description='Authenticated iris-classifier prediction API using registered model versions')
    for workload in [x for x in manifests if x['kind'] == 'Workload']:
        name = workload['metadata']['name']
        if name == 'workbench':
            workload['spec']['container']['env'].append({'key':'AUTH_MODE','value':auth_mode})
        if name in ('workbench', 'mlflow'):
            workload['spec']['endpoints']['http']['visibility'] = ['namespace', 'external']
        if name == 'workbench':
            workload['spec']['dependencies'] = {
                'endpoints': [
                    {'component': 'ollama', 'name': 'http', 'visibility': 'project', 'envBindings': {'address': 'OLLAMA_URL'}},
                    {'project': 'ml-lab', 'component': 'mlflow', 'name': 'http', 'visibility': 'namespace', 'envBindings': {'address': 'MLFLOW_TRACKING_URI'}}],
                'resources': [{'ref': 'vector-database', 'envBindings': {'host': 'VECTOR_DATABASE_HOST', 'port': 'VECTOR_DATABASE_PORT'}}],
            }
        elif name == 'model-serving':
            workload['spec']['dependencies'] = {'endpoints': [{'component': 'mlflow', 'name': 'http', 'visibility': 'project', 'envBindings': {'address': 'MLFLOW_TRACKING_URI'}}]}
    return manifests
