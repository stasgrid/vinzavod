"""Dedicated, persistent PostgreSQL per component and environment namespace.

The caller imports the cached PostgreSQL image and uses a component template
that binds the app's Secret by component name.
"""
import base64
import json
import re
import secrets
from urllib.parse import quote

from factory import cluster

BASE_IMAGE = 'software-factory/python-postgres:3.12'
POSTGRES_IMAGE = 'docker.io/library/postgres@sha256:9a8afca54e7861fd90fab5fdf4c42477a6b1cb7d293595148e674e0a3181de15'

_INIT = '''#!/bin/sh
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\\getenv app_password APP_PASSWORD
SELECT format('CREATE ROLE factory_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L', :'app_password') \\gexec
REVOKE ALL ON DATABASE factory FROM PUBLIC;
GRANT CONNECT ON DATABASE factory TO factory_app;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA app AUTHORIZATION factory_app;
ALTER ROLE factory_app IN DATABASE factory SET search_path = app;
SQL
'''

_CHECK = '''PGPASSWORD="$APP_PASSWORD" psql -h 127.0.0.1 -U factory_app -d factory -v ON_ERROR_STOP=1 -Atc 'SELECT current_user, current_schema(), rolsuper FROM pg_roles WHERE rolname = current_user' '''


def secret_name(component):
    return component + '-db'


def _document(kind, name, namespace, **fields):
    api = {'StatefulSet': 'apps/v1', 'NetworkPolicy': 'networking.k8s.io/v1'}.get(kind, 'v1')
    return dict(apiVersion=api, kind=kind, metadata={'name': name, 'namespace': namespace}, **fields)


def _create_secret(namespace, name, values):
    doc = _document('Secret', name, namespace, type='Opaque', immutable=True,
                    data={k: base64.b64encode(v.encode()).decode() for k, v in values.items()})
    try:
        cluster.kube('create', '-f', '-', data=json.dumps(doc).encode())
    except RuntimeError as exc:
        if not re.search(r'\bAlreadyExists\b', str(exc)):
            raise


def _manifests(namespace, component):
    name = secret_name(component)
    init = name + '-init'
    labels = {'software-factory.dev/database': component}
    env = [{'name': 'POSTGRES_DB', 'value': 'factory'},
           {'name': 'POSTGRES_USER', 'value': 'postgres'},
           {'name': 'PGDATA', 'value': '/var/lib/postgresql/18/docker'}]
    env += [{'name': key, 'valueFrom': {'secretKeyRef': {'name': init, 'key': key}}}
            for key in ('POSTGRES_PASSWORD', 'APP_PASSWORD')]
    return [
        _document('Service', name, namespace, spec={
            'type': 'ClusterIP', 'selector': labels,
            'ports': [{'name': 'postgres', 'port': 5432, 'targetPort': 5432}]}),
        _document('ConfigMap', init, namespace, data={'init.sh': _INIT}),
        _document('StatefulSet', name, namespace, spec={
            'serviceName': name, 'replicas': 1,
            'persistentVolumeClaimRetentionPolicy': {'whenDeleted': 'Retain', 'whenScaled': 'Retain'},
            'selector': {'matchLabels': labels},
            'template': {'metadata': {'labels': labels}, 'spec': {
                'automountServiceAccountToken': False,
                'containers': [{
                    'name': 'postgres', 'image': POSTGRES_IMAGE, 'imagePullPolicy': 'IfNotPresent',
                    'env': env, 'ports': [{'name': 'postgres', 'containerPort': 5432}],
                    'resources': {'requests': {'cpu': '50m', 'memory': '64Mi'},
                                  'limits': {'cpu': '500m', 'memory': '256Mi'}},
                    'readinessProbe': {'exec': {'command': ['sh', '-ec', _CHECK]},
                                       'periodSeconds': 3, 'timeoutSeconds': 5},
                    'volumeMounts': [
                        {'name': 'data', 'mountPath': '/var/lib/postgresql'},
                        {'name': 'init', 'mountPath': '/docker-entrypoint-initdb.d', 'readOnly': True}]}],
                'volumes': [{'name': 'init', 'configMap': {'name': init, 'defaultMode': 0o444}}]}},
            'volumeClaimTemplates': [{'metadata': {'name': 'data'}, 'spec': {
                'accessModes': ['ReadWriteOnce'], 'resources': {'requests': {'storage': '1Gi'}}}}]}),
        _document('NetworkPolicy', name, namespace, spec={
            'podSelector': {'matchLabels': labels}, 'policyTypes': ['Ingress'],
            'ingress': [{'from': [{'podSelector': {'matchLabels': {
                'openchoreo.dev/component': component, 'openchoreo.dev/project': 'software-factory'}}}],
                'ports': [{'protocol': 'TCP', 'port': 5432}]}]})]


def _ready(namespace, component):
    name = secret_name(component)
    try:
        obj = json.loads(cluster.kube('get', 'statefulset', name, '-n', namespace, '-o', 'json'))
        status = obj.get('status', {})
        if (status.get('observedGeneration', 0) < obj['metadata']['generation']
                or status.get('readyReplicas') != 1):
            return False
        result = cluster.kube('exec', '-n', namespace, name + '-0', '--',
                              'sh', '-ec', _CHECK, timeout=15)
        return result.decode().strip() == 'factory_app|app|f'
    except Exception:
        # kubectl/psql diagnostics can contain credentials; never hand them to wait_for.
        return False


def ensure_database(namespace, component, log):
    """Create once, retain credentials/disk, and wait for an authenticated app query.

    Returns non-sensitive connection metadata. No Secret is ever applied/updated,
    including when two callers race to provision the same database.
    """
    for value, limit in ((namespace, 63), (component, 55)):
        if not isinstance(value, str) or len(value) > limit or not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?', value):
            raise ValueError('Invalid PostgreSQL namespace or component name')
    name = secret_name(component)
    try:
        _create_secret(namespace, name + '-init', {
            'POSTGRES_PASSWORD': secrets.token_hex(32), 'APP_PASSWORD': secrets.token_hex(32)})
        # Read the winner's credentials after create/AlreadyExists, never our discarded candidate.
        init = json.loads(cluster.kube('get', 'secret', name + '-init', '-n', namespace, '-o', 'json'))
        password = base64.b64decode(init['data']['APP_PASSWORD'], validate=True).decode()
        if not password:
            raise ValueError('Missing application credential')
        host = name + '.' + namespace + '.svc.cluster.local'
        url = 'postgresql://factory_app:' + quote(password, safe='') + '@' + host + ':5432/factory'
        _create_secret(namespace, name, {'DATABASE_URL': url})
        cluster.apply(_manifests(namespace, component))
        log('PostgreSQL: waiting for persistent database and factory_app authentication')
        cluster.wait_for(lambda: _ready(namespace, component), 'PostgreSQL readiness', timeout=240)
        log('PostgreSQL: persistent database ready; application credentials isolated')
    except Exception:
        raise RuntimeError('PostgreSQL provisioning failed; credentials withheld') from None
    return {'namespace': namespace, 'secret': name, 'service': host, 'database': 'factory'}
