"""Exercise worker death and overlapping app processes through real HTTP."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time

import httpx
import psycopg
import pytest


@contextmanager
def app_process(settings):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env = dict(os.environ, PYTHONPATH=str(Path('services/workbench').resolve()))
    env.update({key.upper(): str(value) for key, value in settings.model_dump().items()})
    process = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'workbench.app:app', '--host', '127.0.0.1',
                                '--port', str(port)], env=env, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{port}', timeout=5,
                          headers={'Authorization': 'Bearer test-platform-token-not-production'}) as client:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                assert process.poll() is None, 'App process exited during startup'
                try:
                    if client.get('/ready').status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(.05)
            else:
                pytest.fail('App did not become ready')
            yield process, client
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=5)


@pytest.fixture
def stalled_mlflow(settings):
    """Only the external MLflow HTTP boundary is doubled; the CLI runs normally."""
    started, release = threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            started.set()
            release.wait(timeout=40)
            self.send_response(503)
            self.end_headers()

        do_POST = do_GET

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield settings.model_copy(update={'mlflow_tracking_uri': f'http://127.0.0.1:{server.server_port}'}), started
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize('overlap', [False, True], ids=['quick-restart', 'surviving-overlap'])
def test_interrupted_recent_training_recovers_without_failing_live_owner(stalled_mlflow, overlap):
    settings, started = stalled_mlflow
    with app_process(settings) as (owner, first):
        response = first.post('/api/train', json={'n_estimators': 1})
        assert response.status_code == 202, response.text
        identifier = response.json()['job_id']
        assert started.wait(timeout=15), 'Training CLI did not reach MLflow'
        assert first.get('/api/jobs/' + identifier).json()['status'] == 'running'
        if not overlap:
            os.killpg(owner.pid, signal.SIGKILL)
            owner.wait(timeout=5)
        with app_process(settings) as (_, second):
            if overlap:
                assert second.get('/api/jobs/' + identifier).json()['status'] == 'running'
                assert second.post('/api/train', json={}).status_code == 409
                # A slow live owner must remain protected even beyond the old cleanup age.
                with psycopg.connect(settings.database_url) as conn:
                    conn.execute("UPDATE jobs SET created_at=now()-interval '11 minutes' WHERE id=%s", (identifier,))
                assert second.post('/api/train', json={}).status_code == 409
                assert first.get('/api/jobs/' + identifier).json()['status'] == 'running'
                os.killpg(owner.pid, signal.SIGKILL)
                owner.wait(timeout=5)
            recovered = second.get('/api/jobs/' + identifier).json()
            assert recovered['status'] == 'failed', recovered
            assert recovered['error'] and recovered['run_id'] is None
            retry = second.post('/api/train', json={'n_estimators': 1})
            assert retry.status_code == 202, retry.text
            assert retry.json()['job_id'] != identifier
            assert second.post('/api/train', json={}).status_code == 409
