"""Supported MLflow authorization hook exercised through a real HTTP server."""
import hashlib
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import uuid
from urllib.parse import urlsplit, urlunsplit

import httpx
import jwt
import psycopg
from psycopg import sql
import pytest

KEY = 'mlflow-bridge-test-signing-key-32-characters'
ADMIN = ('bridge-admin', 'bridge-admin-test-password')
SERVICE = ('platform-trainer', 'restricted-service-test-password')


def assertion(role='viewer', subject='person-viewer', **claims):
    now = int(time.time())
    return jwt.encode({'iss': 'ai-forge-edge', 'aud': 'mlflow', 'sub': subject,
                       'email': 'test@example.test', 'name': 'Test Person', 'role': role,
                       'iat': now, 'exp': now + 60, **claims}, KEY, algorithm='HS256')


@pytest.fixture(scope='module')
def bridge_server(tmp_path_factory, database_url):
    root = tmp_path_factory.mktemp('mlflow-identity')
    databases = ['mlflow_identity_' + uuid.uuid4().hex for _ in range(2)]
    with psycopg.connect(database_url, autocommit=True) as conn:
        for name in databases:
            conn.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    parts = urlsplit(database_url)
    urls = [urlunsplit(('postgresql+psycopg', parts.netloc, '/' + name, '', '')) for name in databases]
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    config = root / 'auth.ini'
    config.write_text('[mlflow]\ndefault_permission = NO_PERMISSIONS\ndatabase_uri = ' + urls[1] +
                      '\nadmin_username = ' + ADMIN[0] + '\nadmin_password = ' + ADMIN[1] +
                      '\nauthorization_function = workbench.mlflow_identity:authenticate_request\n')
    package = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=str(package), MLFLOW_AUTH_CONFIG_PATH=str(config),
               MLFLOW_FLASK_SERVER_SECRET_KEY='bridge-test-secret-not-production', MLFLOW_IDENTITY_KEY=KEY,
               MLFLOW_SERVER_ENABLE_JOB_EXECUTION='false', MLFLOW_ENABLE_TELEMETRY='false')
    log = (root / 'server.log').open('w')
    process = subprocess.Popen([sys.executable, '-m', 'mlflow', 'server', '--app-name', 'basic-auth',
        '--host', '127.0.0.1', '--port', str(port), '--workers', '2', '--backend-store-uri', urls[0],
        '--serve-artifacts', '--artifacts-destination', str(root / 'artifacts')], env=env, cwd=root, stdout=log, stderr=log)
    url = f'http://127.0.0.1:{port}'
    try:
        for _ in range(300):
            if process.poll() is not None:
                pytest.fail('MLflow exited: ' + (root / 'server.log').read_text()[-4000:])
            try:
                if httpx.get(url + '/health', timeout=.5).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(.1)
        else:
            pytest.fail('MLflow failed to start')
        yield url
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        log.close()
        with psycopg.connect(database_url, autocommit=True) as conn:
            for name in databases:
                conn.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))


def test_bridge_human_roles_demotion_forgery_and_service_credentials(bridge_server):
    with httpx.Client(base_url=bridge_server, timeout=15) as client:
        search = '/api/2.0/mlflow/experiments/search'
        assert client.post(search, json={'max_results': 100}).status_code == 401
        fixed = client.post('/api/2.0/mlflow/experiments/create', json={'name': 'platform-iris'}, auth=ADMIN)
        assert fixed.status_code == 200
        experiment = fixed.json()['experiment_id']
        outside = client.post('/api/2.0/mlflow/experiments/create', json={'name': 'outside-team'}, auth=ADMIN).json()['experiment_id']
        assert client.post('/api/2.0/mlflow/registered-models/create', json={'name': 'iris-classifier'}, auth=ADMIN).status_code == 200
        assert client.post('/api/2.0/mlflow/users/create', json={'username': SERVICE[0], 'password': SERVICE[1]}, auth=ADMIN).status_code == 200
        assert client.post('/api/3.0/mlflow/users/permissions/grant',
                           json={'username': SERVICE[0], 'resource_type': 'experiment', 'resource_id': experiment, 'permission': 'EDIT'}, auth=ADMIN).status_code == 200
        for role in ('viewer', 'editor', 'admin'):
            headers = {'X-Forge-Identity': assertion(role, 'person-' + role)}
            response = client.post(search, json={'max_results': 100}, headers=headers)
            assert response.status_code == 200, response.text
            names = {exp['name'] for exp in response.json()['experiments']}
            assert 'platform-iris' in names
            assert ('outside-team' in names) == (role == 'admin')
            created = client.post('/api/2.0/mlflow/experiments/create', json={'name': 'created-' + role}, headers=headers)
            assert created.status_code == (200 if role == 'admin' else 403), created.text
            run = client.post('/api/2.0/mlflow/runs/create', json={'experiment_id': experiment}, headers=headers)
            assert run.status_code == (403 if role == 'viewer' else 200), run.text
            updated = client.patch('/api/2.0/mlflow/registered-models/update',
                                   json={'name': 'iris-classifier', 'description': role}, headers=headers)
            assert updated.status_code == (403 if role == 'viewer' else 200), updated.text
        # Earlier admin ownership cannot survive demotion into a fixed READ role.
        admin_experiments = client.post(search, json={'max_results': 100},
                                        headers={'X-Forge-Identity': assertion('admin', 'person-admin')}).json()['experiments']
        former_owned = next(exp['experiment_id'] for exp in admin_experiments if exp['name'] == 'created-admin')
        demoted = {'X-Forge-Identity': assertion('viewer', 'person-admin')}
        assert client.post('/api/2.0/mlflow/experiments/create', json={'name': 'demotion-bypass'}, headers=demoted).status_code == 403
        assert client.post('/api/2.0/mlflow/runs/create', json={'experiment_id': experiment}, headers=demoted).status_code == 403
        assert client.post('/api/2.0/mlflow/runs/create', json={'experiment_id': former_owned}, headers=demoted).status_code == 403
        assert client.post('/api/2.0/mlflow/registered-models/create', json={'name': 'outside'}, headers=demoted).status_code == 403
        for token in ('forged', assertion(exp=1), assertion(aud='wrong'), assertion(iss='wrong'), assertion(role='unknown'),
                      assertion(exp=int(time.time()) + 3600), assertion(sub='')):
            assert client.post(search, json={'max_results': 100}, headers={'X-Forge-Identity': token}, auth=ADMIN).status_code in (401, 403)
        human_username = 'forge-' + hashlib.sha256(b'person-admin').hexdigest() + '-admin'
        assert client.patch('/api/2.0/mlflow/users/update-password',
                            json={'username': human_username, 'password': 'attempt-local-password'}, auth=ADMIN).status_code == 200
        assert client.post(search, json={'max_results': 100}, auth=(human_username, 'attempt-local-password')).status_code == 401
        assert client.post('/api/2.0/mlflow/runs/create', json={'experiment_id': experiment}, auth=SERVICE).status_code == 200
        assert client.post('/api/2.0/mlflow/runs/create', json={'experiment_id': outside}, auth=SERVICE).status_code == 403
        assert client.post('/api/2.0/mlflow/users/create', json={'username': 'bypass', 'password': 'bypass-password-only'}, auth=SERVICE).status_code == 403
        # Browser identities have separate stable usernames, never the Basic administrator.
        users = client.get('/api/2.0/mlflow/users/list', auth=ADMIN)
        assert users.status_code == 200
        usernames = {user['username'] for user in users.json()['users']}
        for role in ('viewer', 'editor', 'admin'):
            assert 'forge-' + hashlib.sha256(('person-' + role).encode()).hexdigest() + '-' + role in usernames


def test_concurrent_role_assertions_cannot_borrow_admin_permissions(bridge_server):
    from concurrent.futures import ThreadPoolExecutor
    with httpx.Client(base_url=bridge_server, timeout=20) as client:
        response = client.post('/api/2.0/mlflow/experiments/search', json={'max_results': 100}, auth=ADMIN)
        experiment = next(exp['experiment_id'] for exp in response.json()['experiments'] if exp['name'] == 'platform-iris')
        def attempt(number):
            role = 'admin' if number % 2 else 'viewer'
            result = client.post('/api/2.0/mlflow/runs/create', json={'experiment_id': experiment},
                                 headers={'X-Forge-Identity': assertion(role, 'same-concurrent-subject')})
            return role, result.status_code
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(attempt, range(32)))
    assert all(status == (200 if role == 'admin' else 403) for role, status in outcomes), outcomes


def test_native_artifacts_keep_roles_isolated_during_concurrent_puts(bridge_server):
    from concurrent.futures import ThreadPoolExecutor
    with httpx.Client(base_url=bridge_server, timeout=30) as client:
        experiments = client.post('/api/2.0/mlflow/experiments/search', json={'max_results': 100}, auth=ADMIN).json()['experiments']
        paths = {}
        for name in ('platform-iris', 'outside-team'):
            experiment = next(exp['experiment_id'] for exp in experiments if exp['name'] == name)
            run = client.post('/api/2.0/mlflow/runs/create', json={'experiment_id': experiment}, auth=ADMIN).json()['run']
            paths[name] = run['info']['artifact_uri'].split(':', 1)[1]
        subject = 'same-native-artifact-subject'
        headers = {role: {'X-Forge-Identity': assertion(role, subject)} for role in ('viewer', 'editor', 'admin')}
        for prefix in ('/api/2.0', '/ajax-api/2.0'):
            fixed = prefix + '/mlflow-artifacts/artifacts' + paths['platform-iris']
            outside = prefix + '/mlflow-artifacts/artifacts' + paths['outside-team']
            assert client.put(fixed + '/readable.txt', content=b'logged training artifact', headers=headers['editor']).status_code == 200
            read = client.get(fixed + '/readable.txt', headers=headers['viewer'])
            assert read.status_code == 200 and read.content == b'logged training artifact'
            assert client.put(fixed + '/viewer-denied.txt', content=b'forbidden', headers=headers['viewer']).status_code == 403
            assert client.put(outside + '/editor-denied.txt', content=b'forbidden', headers=headers['editor']).status_code == 403
            assert client.put(outside + '/outside-readable.txt', content=b'outside team scope', headers=headers['admin']).status_code == 200
            for denied in ('viewer', 'editor'):
                assert client.get(outside + '/outside-readable.txt', headers=headers[denied]).status_code == 403

            def attempt(number):
                role = ('viewer', 'editor', 'admin')[number % 3]
                target = outside if number % 2 else fixed
                response = client.put(target + f'/concurrent-{number}.txt', content=b'concurrent artifact', headers={'X-Forge-Identity': assertion(role, subject)})
                expected = 200 if role == 'admin' or (role == 'editor' and target == fixed) else 403
                return role, target == fixed, response.status_code, expected

            with ThreadPoolExecutor(max_workers=24) as pool:
                outcomes = list(pool.map(attempt, range(192)))
            assert all(actual == expected for _, _, actual, expected in outcomes), outcomes
            # The unchanged restricted Basic service may upload/download its own
            # experiment artifacts and still cannot touch another experiment.
            assert client.put(fixed + '/service.txt', content=b'service model artifact', auth=SERVICE).status_code == 200
            assert client.get(fixed + '/service.txt', auth=SERVICE).content == b'service model artifact'
            assert client.put(outside + '/service-denied.txt', content=b'forbidden', auth=SERVICE).status_code == 403
            assert client.get(outside + '/outside-readable.txt', auth=SERVICE).status_code == 403


def test_same_subject_roles_have_distinct_stable_managed_principals(bridge_server):
    subject = 'stable-immutable-identity'
    with httpx.Client(base_url=bridge_server, timeout=15) as client:
        observed = {}
        for role in ('viewer', 'editor', 'admin'):
            response = client.get('/api/2.0/mlflow/users/current',
                                  headers={'X-Forge-Identity': assertion(role, subject)})
            assert response.status_code == 200
            user = response.json()['user']
            assert user['is_admin'] == (role == 'admin')
            observed[role] = user['username']
        assert len(set(observed.values())) == 3, observed
        for role, username in observed.items():
            assert username == 'forge-' + hashlib.sha256(subject.encode()).hexdigest() + '-' + role
            # Inspect before another same-role login: a later different-role
            # login must not rewrite this account's privilege level.
            persisted = client.get('/api/2.0/mlflow/users/get', params={'username': username}, auth=ADMIN)
            assert persisted.status_code == 200
            assert persisted.json()['user']['is_admin'] == (role == 'admin')
            response = client.get('/api/2.0/mlflow/users/current',
                                  headers={'X-Forge-Identity': assertion(role, subject)})
            assert response.json()['user']['username'] == username
