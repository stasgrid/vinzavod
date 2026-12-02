"""Only external HTTP inference is doubled; PostgreSQL is disposable and real."""
import json
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope='session')
def database_url():
    name = 'workbench-test-' + uuid.uuid4().hex[:10]
    subprocess.run(['docker', 'run', '-d', '--rm', '--name', name,
                    '-e', 'POSTGRES_PASSWORD=workbench-test-only', '-e', 'POSTGRES_DB=workbench_test',
                    '-p', '127.0.0.1::5432', 'pgvector/pgvector:pg16'], check=True, capture_output=True)
    try:
        port = subprocess.check_output(['docker', 'port', name, '5432/tcp'], text=True).strip().rsplit(':', 1)[1]
        url = f'postgresql://postgres:workbench-test-only@127.0.0.1:{port}/workbench_test'
        for _ in range(100):
            try:
                with psycopg.connect(url, autocommit=True) as conn:
                    conn.execute('CREATE EXTENSION IF NOT EXISTS vector')
                break
            except psycopg.OperationalError:
                time.sleep(.1)
        else:
            pytest.fail('Disposable PostgreSQL did not become ready')
        yield url
    finally:
        subprocess.run(['docker', 'stop', name], capture_output=True, check=True)


@pytest.fixture
def ollama():
    state = {'unavailable': False, 'dimension': 1024}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"models":[]}')

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if state['unavailable']:
                self.send_response(503)
                self.end_headers()
                return
            if self.path == '/api/embed':
                def embedding(text):
                    vector = [0.0] * state['dimension']
                    vector[0 if any(w in text.lower() for w in ['python', 'program']) else 1] = state.get('component', 1.0)
                    return vector
                result = {'embeddings': [embedding(text) for text in body['input']]}
            elif self.path == '/api/chat':
                if 'chat_gate' in state:
                    state['chat_started'].set()
                    state['chat_gate'].wait(timeout=10)
                result = {'message': {'content': 'Ollama says: Python is a programming language. [1]'}}
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state['url'] = f'http://127.0.0.1:{server.server_port}'
    yield state
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def settings(tmp_path, database_url, ollama):
    from workbench.settings import Settings
    schema = 'test_' + uuid.uuid4().hex
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA {schema}')
    return Settings(
        database_url=database_url + f'?options=-csearch_path%3D{schema},public',
        ollama_url=ollama['url'], mlflow_tracking_uri='http://127.0.0.1:2',
        mlflow_tracking_username='test-user', mlflow_tracking_password='test-password-only',
        platform_token='test-platform-token-not-production', session_secret='test-session-secret-not-production',
        static_dir=str(tmp_path / 'static'), guide_dir=str(tmp_path / 'guides'), template_dir=str(tmp_path / 'templates'),
    )


@pytest.fixture
def client(settings):
    from workbench.app import create_app
    with TestClient(create_app(settings)) as client:
        yield client


@pytest.fixture
def authorized(client):
    client.headers['Authorization'] = 'Bearer test-platform-token-not-production'
    return client


@pytest.fixture(scope='session')
def mlflow_server(tmp_path_factory):
    import os
    import socket
    import httpx
    root = tmp_path_factory.mktemp('mlflow')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    config = root / 'auth.ini'
    config.write_text('[mlflow]\ndefault_permission = NO_PERMISSIONS\ndatabase_uri = sqlite:///' + str(root / 'auth.db') +
                      '\nadmin_username = test-user\nadmin_password = test-password-only\nauthorization_function = mlflow.server.auth:authenticate_request_basic_auth\n')
    env = dict(os.environ, MLFLOW_AUTH_CONFIG_PATH=str(config), MLFLOW_FLASK_SERVER_SECRET_KEY='test-server-secret-only')
    log = (root / 'server.log').open('w')
    import sys
    process = subprocess.Popen([sys.executable, '-m', 'mlflow', 'server', '--app-name', 'basic-auth', '--host', '127.0.0.1',
        '--port', str(port), '--workers', '1', '--backend-store-uri', 'sqlite:///' + str(root / 'tracking.db'),
        '--serve-artifacts', '--artifacts-destination', str(root / 'artifacts')], env=env, cwd=root, stdout=log, stderr=log)
    url = f'http://127.0.0.1:{port}'
    try:
        for _ in range(300):
            if process.poll() is not None:
                pytest.fail('MLflow server stopped: ' + (root / 'server.log').read_text()[-3000:])
            try:
                response = httpx.get(url + '/health', timeout=.5)
                if response.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(.1)
        else:
            pytest.fail('MLflow server did not start')
        yield url
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        log.close()
