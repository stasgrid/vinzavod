"""Exercise the fixed release workflow with a local substitute for the disposable guest."""
from contextlib import contextmanager
import re
import socket
import subprocess
import sys

import pytest

from factory import kata_claims, release_harness
from factory.devops import kata_verified, source_digest
from factory.pipeline import Pipeline
from factory.store import Store


@pytest.mark.skipif(not release_harness.executable().is_file(), reason='Build factory-harness for the integration test')
@pytest.mark.parametrize('bad_field, observed, passed', [
    (None, 300000, True), ('difference_kopecks', 17, False), ('actual_kopecks', 300000, False),
    ('status', 300000, False), ('document', None, False), ('duplicate', None, False),
    ('malformed', None, False),
])
def test_release_observes_guest_application_and_gates_build(tmp_path, monkeypatch, bad_field, observed, passed):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    app_code = '''
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type','text/html')
        self.end_headers()
        self.wfile.write(b'ok')
    def do_POST(self):
        assert self.path == '/api/reconcile'
        data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        expected, = data['expected']
        received, = data['received']
        assert expected['amount'] == '48000.00' and received['amount'] == '45000.00'
        assert expected['party'] == received['party'] and expected['document'] == received['document']
        row = dict(party=expected['party'], document=expected['document'], status='difference',
                   expected_kopecks=4800000, actual_kopecks=4500000, difference_kopecks=300000)
        if bad_field in row:
            row[bad_field] = 17
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        rows = [row,row] if bad_field == 'duplicate' else [row]
        self.wfile.write(b'{' if bad_field == 'malformed' else json.dumps({'rows':rows}).encode())
HTTPServer(('127.0.0.1', PORT), Handler).serve_forever()
'''
    files = [{'path':'app.py','content':f'PORT = {port}\nbad_field = {bad_field!r}\n' + app_code}]
    guest = dict(runtime='kata-clh', sandbox_id='claimed-pod', pod='claimed-pod', claim='test-claim',
                 uid='uid', node='test-node')

    @contextmanager
    def local_guest(purpose, minutes, on_progress):
        assert "business_check" not in store.get(task_id)["harness"]
        yield guest

    def local_exec(allocated, uploads, script, expected, code, timeout):
        assert allocated is guest
        for name, content in uploads.items():
            (tmp_path / name).write_bytes(content)
        # The host runs other services on 8080. Forward the guest's loopback to a private test port.
        prefix = f'''import http.client
orig = http.client.HTTPConnection
http.client.HTTPConnection = lambda host, port, **kwargs: orig(host, {port}, **kwargs)
'''
        marker = subprocess.check_output([sys.executable, '-I', '-c', prefix + script],
                                         cwd=tmp_path, timeout=timeout, text=True).strip()
        assert re.fullmatch(expected, marker), marker
        return ['test-kernel', marker]

    monkeypatch.setattr(kata_claims, '_guest', local_guest)
    monkeypatch.setattr(kata_claims, '_check', local_exec)
    store = Store(tmp_path / 'tasks')
    task_id = store.create('test', 'test', 'missing-documents', execution_mode='single')['id']
    # A prior health-only validation must trigger a new guest before the release.
    old = dict(runtime='kata-clh', sandbox_id='old-pod', ok=True, health_status=200,
               root_status=200, sha256=source_digest(files))
    store.update(task_id, status='review', files=files, validation=old,
                 business_scenario='missing-documents-v1', harness={'status':'running'})
    pipeline = Pipeline(store)
    def deploy(task_id, environment):
        assert kata_verified(store.get(task_id))
        store.update(task_id, deployments=[dict(environment=environment, status='running',
                                                 release='immutable', url='/preview')])
    monkeypatch.setattr(pipeline, 'build_and_deploy', deploy)
    if passed:
        release_harness.run(pipeline, task_id, False)
    else:
        with pytest.raises(RuntimeError):
            release_harness.run(pipeline, task_id, False)
    task = store.get(task_id)
    assert bool(task['deployments']) == passed
    check = task['harness'].get('business_check', {})
    assert check.get('name') and check['passed'] is passed
    assert (check['expected_kopecks'], check['actual_kopecks']) == (300000, observed)
    assert task['harness']['kata']['sandbox_id'] == 'claimed-pod'
    assert task['harness']['kata']['root_status'] == task['harness']['kata']['health_status'] == 200
    assert task['kata_check']['status'] == 'passed'
    assert any('POST /api/reconcile' in event['message'] for event in task['logs'])
    assert kata_verified(task) is passed
    if passed:
        task['files'][0]['content'] += '\n# changed'
        assert not kata_verified(task)


def test_failed_business_check_can_be_retested_without_generating_sources(tmp_path):
    from fastapi.testclient import TestClient
    from factory.app import create_app
    app = create_app(tmp_path, start_workers=False)
    store = app.state.store
    files = [{'path':'app.py', 'content':'print(1)'}]
    task = store.create('test', 'test', 'missing-documents', model_provider='codex', execution_mode='single')
    store.update(task['id'], status='failed', files=files, business_scenario='missing-documents-v1',
                 harness={'status':'failed','step':'kata','business_check':{'passed':False}})
    with TestClient(app, base_url='http://127.0.0.1') as client:
        response = client.post(f"/api/tasks/{task['id']}/harness", json={})
        assert response.status_code == 202
        assert response.json()['status'] == 'review'
        assert response.json()['files'] == files
        assert client.post(f"/api/tasks/{task['id']}/harness", json={}).status_code == 409


def test_manual_promotion_blocks_old_health_only_evidence(tmp_path):
    from fastapi.testclient import TestClient
    from factory.app import create_app
    app = create_app(tmp_path, start_workers=False)
    store = app.state.store
    files = [{'path':'app.py','content':'print(1)'}]
    task = store.create('test', 'test', 'missing-documents')
    store.update(task['id'], files=files, status='running', image='old-image', approved_at='yesterday',
                 business_scenario='missing-documents-v1', deployments=[{'status':'running',
                 'environment':'development','tests_passed':True}], validation={'runtime':'kata-clh','ok':True,
                 'root_status':200,'health_status':200,'sandbox_id':'old','sha256':source_digest(files)})
    with TestClient(app, base_url='http://127.0.0.1') as client:
        assert client.post(f"/api/tasks/{task['id']}/deploy", json={'environment':'staging'}).status_code == 409
        assert store.get(task['id'])['status'] == 'running'


def test_task_card_approval_runs_business_check_on_existing_sources(tmp_path):
    from fastapi.testclient import TestClient
    from factory.app import create_app
    app = create_app(tmp_path, start_workers=False)
    store = app.state.store
    files = [{'path':'app.py', 'content':'print(1)'}]
    task = store.create('test', 'test', 'missing-documents', model_provider='openai', execution_mode='single')
    store.update(task['id'], status='review', files=files, business_scenario='missing-documents-v1',
                 validation={'runtime':'kata-clh','ok':True,'root_status':200,'health_status':200,
                             'sandbox_id':'generation','sha256':source_digest(files)})
    with TestClient(app, base_url='http://127.0.0.1') as client:
        response = client.post(f"/api/tasks/{task['id']}/approve")
        assert response.status_code == 200
        record = response.json()
        assert record['harness']['status'] == 'running' and record['status'] == 'review'
        assert record['files'] == files and 'approved_at' not in record
        assert record['manual_actions'] == 1
        assert client.post(f"/api/tasks/{task['id']}/approve").status_code == 409


def test_failed_generation_before_business_step_is_not_released_as_review(tmp_path):
    from fastapi.testclient import TestClient
    from factory.app import create_app
    app = create_app(tmp_path, start_workers=False)
    store = app.state.store
    task = store.create('test', 'test', 'missing-documents')
    store.update(task['id'], status='failed', files=[{'path':'app.py', 'content':'print(1)'}],
                 business_scenario='missing-documents-v1', harness={'status':'failed','step':'kata'})
    with TestClient(app, base_url='http://127.0.0.1') as client:
        assert client.post(f"/api/tasks/{task['id']}/harness", json={}).status_code == 409
