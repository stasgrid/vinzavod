import base64
import json

import pytest

from factory import postgres


class Cluster:
    def __init__(self):
        self.secrets = {}
        self.docs = []
        self.calls = []
        self.conflict = False

    def kube(self, *args, data=None, **kwargs):
        self.calls.append(args)
        if args[0] == 'create':
            doc = json.loads(data)
            key = (doc['metadata']['namespace'], doc['metadata']['name'])
            if key in self.secrets:
                raise RuntimeError('AlreadyExists')
            self.secrets[key] = doc
            if self.conflict:
                raise RuntimeError('AlreadyExists')
            return b'created'
        if args[:2] == ('get', 'secret'):
            key = (args[args.index('-n') + 1], args[2])
            return json.dumps(self.secrets.get(key)).encode()
        if args[:2] == ('get', 'statefulset'):
            return json.dumps({'metadata': {'generation': 1}, 'status': {
                'observedGeneration': 1, 'readyReplicas': 1}}).encode()
        if args[0] == 'exec':
            return b'factory_app|app|f\n'
        raise AssertionError(args)

    def apply(self, docs):
        self.docs.extend(docs)
        return 'applied'


@pytest.fixture
def cluster(monkeypatch):
    fake = Cluster()
    monkeypatch.setattr(postgres.cluster, 'kube', fake.kube)
    monkeypatch.setattr(postgres.cluster, 'apply', fake.apply)
    def wait(fn, description, timeout=240):
        assert fn(), description
    monkeypatch.setattr(postgres.cluster, 'wait_for', wait)
    return fake


def decode(secret):
    return {k: base64.b64decode(v).decode() for k, v in secret['data'].items()}


def test_database_is_persistent_private_and_least_privileged(cluster):
    logs = []
    postgres.ensure_database('dev', 'orders-123', logs.append)
    assert postgres.BASE_IMAGE == 'software-factory/python-postgres:3.12'
    assert postgres.secret_name('orders-123') == 'orders-123-db'
    app = decode(cluster.secrets[('dev', 'orders-123-db')])
    init = decode(cluster.secrets[('dev', 'orders-123-db-init')])
    assert set(app) == {'DATABASE_URL'}
    assert app['DATABASE_URL'].startswith('postgresql://factory_app:')
    assert '@orders-123-db.dev.svc.cluster.local:5432/factory' in app['DATABASE_URL']
    assert init['POSTGRES_PASSWORD'] != init['APP_PASSWORD']
    docs = {d['kind']: d for d in cluster.docs}
    assert all(d['metadata']['namespace'] == 'dev' for d in cluster.docs)
    assert docs['Service']['spec']['type'] == 'ClusterIP'
    spec = docs['StatefulSet']['spec']
    assert spec['replicas'] == 1
    assert spec['persistentVolumeClaimRetentionPolicy'] == {'whenDeleted': 'Retain', 'whenScaled': 'Retain'}
    assert spec['volumeClaimTemplates'][0]['spec']['resources']['requests']['storage'] == '1Gi'
    pod = spec['template']['spec']
    assert pod['automountServiceAccountToken'] is False
    container = pod['containers'][0]
    assert container['image'] == postgres.POSTGRES_IMAGE
    assert container['image'].endswith('9a8afca54e7861fd90fab5fdf4c42477a6b1cb7d293595148e674e0a3181de15')
    assert {'name': 'PGDATA', 'value': '/var/lib/postgresql/18/docker'} in container['env']
    assert any(m['mountPath'] == '/var/lib/postgresql' for m in container['volumeMounts'])
    assert 'openchoreo.dev/component' not in spec['template']['metadata']['labels']
    script = docs['ConfigMap']['data']['init.sh']
    for required in ['NOSUPERUSER', 'NOCREATEDB', 'NOCREATEROLE', 'NOREPLICATION',
                     'NOBYPASSRLS', 'REVOKE ALL ON DATABASE', 'REVOKE ALL ON SCHEMA public',
                     'CREATE SCHEMA app AUTHORIZATION factory_app', 'search_path']:
        assert required in script
    peer = docs['NetworkPolicy']['spec']['ingress'][0]['from'][0]
    assert peer == {'podSelector': {'matchLabels': {
        'openchoreo.dev/component': 'orders-123', 'openchoreo.dev/project': 'software-factory'}}}
    assert any(c[0] == 'exec' for c in cluster.calls)
    for value in [*app.values(), *init.values()]:
        assert value not in '\n'.join(logs)


def test_repeated_provisioning_and_create_conflicts_do_not_rotate(cluster):
    cluster.conflict = True
    postgres.ensure_database('dev', 'orders-123', lambda _: None)
    original = dict(cluster.secrets)
    postgres.ensure_database('dev', 'orders-123', lambda _: None)
    assert cluster.secrets == original
    postgres.ensure_database('stage', 'orders-123', lambda _: None)
    assert decode(cluster.secrets[('stage', 'orders-123-db')]) != decode(cluster.secrets[('dev', 'orders-123-db')])


def test_errors_never_expose_secret_payloads(cluster, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError('credential-must-not-leak ' + str(kwargs.get('data')))
    monkeypatch.setattr(postgres.cluster, 'kube', fail)
    logs = []
    with pytest.raises(RuntimeError) as exc:
        postgres.ensure_database('dev', 'orders-123', logs.append)
    assert 'credential-must-not-leak' not in str(exc.value)
    assert 'credential-must-not-leak' not in '\n'.join(logs)


def test_conflict_uses_existing_init_password_for_new_app_secret(cluster):
    cluster.secrets[('dev', 'orders-123-db-init')] = {'data': {
        'POSTGRES_PASSWORD': base64.b64encode(b'original-admin').decode(),
        'APP_PASSWORD': base64.b64encode(b'original-app:p@ss').decode()}}
    postgres.ensure_database('dev', 'orders-123', lambda _: None)
    app = decode(cluster.secrets[('dev', 'orders-123-db')])
    assert 'factory_app:original-app%3Ap%40ss@' in app['DATABASE_URL']
    assert decode(cluster.secrets[('dev', 'orders-123-db-init')])['POSTGRES_PASSWORD'] == 'original-admin'


def test_readiness_requires_app_role_schema_and_non_superuser(cluster, monkeypatch):
    kube = cluster.kube
    def wrong_role(*args, **kwargs):
        return b'postgres|public|t\n' if args[0] == 'exec' else kube(*args, **kwargs)
    monkeypatch.setattr(postgres.cluster, 'kube', wrong_role)
    assert not postgres._ready('dev', 'orders-123')
    def failed_query(*args, **kwargs):
        raise RuntimeError('private-password')
    monkeypatch.setattr(postgres.cluster, 'kube', failed_query)
    assert not postgres._ready('dev', 'orders-123')


def test_timeout_is_failure_without_sensitive_diagnostics(cluster, monkeypatch):
    def timeout(*args, **kwargs):
        raise RuntimeError('private-password from underlying tool')
    monkeypatch.setattr(postgres.cluster, 'wait_for', timeout)
    logs = []
    with pytest.raises(RuntimeError, match='credentials withheld') as exc:
        postgres.ensure_database('dev', 'orders-123', logs.append)
    assert 'private-password' not in str(exc.value)
    assert not any('database ready' in entry for entry in logs)


@pytest.mark.parametrize('namespace,component', [('bad/ns', 'orders'), ('dev', '../orders'), ('dev', 'x' * 60)])
def test_invalid_names_fail_before_cluster_calls(cluster, namespace, component):
    with pytest.raises(ValueError):
        postgres.ensure_database(namespace, component, lambda _: None)
    assert not cluster.calls
