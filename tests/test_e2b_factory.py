from contextlib import contextmanager
import json
from threading import Barrier

import httpx
from fastapi.testclient import TestClient

from agent_runtime.swarm_worker import instructions
from factory.app import create_app
from factory.pipeline import Pipeline
from tests.test_swarm import FILES, RESPONSES


PAYLOAD = {'title': 'График', 'prompt': 'Implement a greeting page', 'slug': 'oncall-demo'}


def test_qwen_uses_native_json_with_a_local_output_budget(monkeypatch):
    from factory import model
    from agent_runtime.swarm_worker import ROLE_SCHEMAS

    monkeypatch.setenv('OPENAI_API_KEY', 'private-api-test')
    monkeypatch.setenv('FACTORY_LLM_BASE_URL', 'http://127.0.0.1:11436/v1')
    real_client = httpx.Client

    def native_ollama(request):
        assert str(request.url) == 'http://127.0.0.1:11436/api/chat'
        assert 'authorization' not in request.headers
        payload = json.loads(request.content)
        assert payload['format'] == ROLE_SCHEMAS['reviewer']
        # Threads match the Ollama pod CPU limit; the model stays loaded between role calls.
        assert payload['options'] == {'num_ctx':5120, 'num_predict':700, 'num_thread':4}
        assert payload['keep_alive'] == '15m'
        assert 'private-api-test' not in request.content.decode()
        return httpx.Response(200, json={'message':{'content':'{"approved":true,"errors":[]}'}})

    def client(**options):
        assert options['trust_env'] is False
        return real_client(transport=httpx.MockTransport(native_ollama), **options)

    monkeypatch.setattr(model.httpx, 'Client', client)
    assert json.loads(model.complete('ollama', 'Return JSON', {'files':{}}, local_tokens=700,
                                     schema=ROLE_SCHEMAS['reviewer']))['approved']


def test_status_requires_the_openchoreo_controller_and_refreshes_e2b_key(monkeypatch):
    from factory import cluster, e2b_runtime, model

    replicas = 0
    configured = False
    monkeypatch.setattr(cluster, '_cached', {'at':0, 'value':None})
    monkeypatch.setattr(cluster, 'read_status', lambda path, default: default)
    monkeypatch.setattr(model, 'local_available', lambda: True)
    monkeypatch.setattr(e2b_runtime, 'configured', lambda: configured)

    def kube(*arguments, **kwargs):
        if arguments[:2] == ('get','nodes'):
            return json.dumps({'items':[{'status':{'conditions':[{'type':'Ready','status':'True'}]}}]})
        assert arguments[:3] == ('get','deployment','controller-manager')
        return json.dumps({'metadata':{'generation':1},'status':{'observedGeneration':1,'availableReplicas':replicas}})

    monkeypatch.setattr(cluster, 'kube', kube)
    status = cluster.status()
    assert status['deployment']['available'] is False
    assert status['e2b']['available'] is False
    configured = True
    assert cluster.status()['e2b']['available'] is True
    replicas = 1
    cluster._cached['at'] = 0
    assert cluster.status()['deployment']['available'] is True


def test_missing_e2b_blocks_start_but_keeps_draft(tmp_path, monkeypatch):
    from factory import e2b_runtime

    monkeypatch.setattr(e2b_runtime, 'configured', lambda: False)
    app = create_app(tmp_path)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        draft = client.post('/api/tasks', json={**PAYLOAD, 'start': False}).json()
        assert draft['agent_runtime'] == 'e2b'
        assert draft['execution_mode'] == 'swarm'
        assert client.post(f"/api/tasks/{draft['id']}/start", json={}).status_code == 503
        assert client.post('/api/tasks', json=PAYLOAD).status_code == 503
        assert app.state.store.get(draft['id'])['status'] == 'draft'
        assert len(app.state.store.list()) == 1


def test_review_and_promotion_require_current_evidence(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        draft = client.post('/api/tasks', json=PAYLOAD).json()
        task_id = draft['id']
        path = f'/api/tasks/{task_id}'
        app.state.store.update(task_id, status='review')
        assert client.post(path + '/approve').status_code == 409

        app.state.store.update(task_id, status='running', approved_at='now', image='factory:test',
            deployments=[{'environment':'staging','status':'running','tests_passed':True}],
            deployment_errors={'staging':'Failed the latest verification'})
        assert client.post(path + '/deploy', json={'environment':'production'}).status_code == 409
        assert app.state.store.get(task_id)['status'] == 'running'


def test_factory_runs_four_role_sandboxes_and_checks_bundle_before_review(tmp_path, monkeypatch):
    from factory import e2b_runtime, model

    closed = []
    concurrent = Barrier(2, timeout=5)
    checks = []

    @contextmanager
    def role_session(role):
        class Worker:
            sandbox_id = f'e2b-{role}'

            def check(self, result, files=None):
                checks.append(role)
                if role == 'reviewer':
                    assert files == {file['path']: file['content'] for file in FILES}
        try:
            yield Worker()
        finally:
            closed.append(role)

    def complete(provider, system, data, *, local_tokens, schema):
        assert provider == 'openai'
        role = next(role for role in RESPONSES if instructions(role, 'standard') == system)
        if role in ('server', 'ui'):
            concurrent.wait()
        return json.dumps(RESPONSES[role])

    def validate(files):
        assert checks[0] == 'analyst'
        assert set(checks) == set(closed) == set(RESPONSES)
        assert files == FILES
        return {'ok': True, 'runtime': 'e2b', 'health_status': 200, 'sandbox_id': 'e2b-health'}

    monkeypatch.setattr(e2b_runtime, 'role_session', role_session)
    monkeypatch.setattr(e2b_runtime, 'validate', validate)
    monkeypatch.setattr(model, 'complete', complete)
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        task = client.post('/api/tasks', json={**PAYLOAD, 'model_provider':'openai'}).json()
        Pipeline(app.state.store).generate(task['id'])
        task = app.state.store.get(task['id'])
        assert task['status'] == 'review'
        assert task['agent']['name'] == 'E2B'
        assert task['validation']['sandbox_id'] == 'e2b-health'
        assert {item['sandbox_id'] for item in task['swarm']} == {f'e2b-{role}' for role in RESPONSES}
        assert (tmp_path / task['id'] / 'workspace' / 'Dockerfile').is_file()


def test_runtime_failure_triggers_server_self_heal(tmp_path, monkeypatch):
    from factory import e2b_runtime, model

    @contextmanager
    def role_session(role):
        class Worker:
            sandbox_id = f'e2b-{role}'

            def check(self, result, files=None):
                pass
        yield Worker()

    repairs, reviews = [], []

    def complete(provider, system, data, *, local_tokens, schema):
        role = next(role for role in RESPONSES if instructions(role, 'standard') == system)
        if role == 'server' and 'errors' in data:
            repairs.append(data['errors'][0]['message'])
            assert set(data['files']) == {file['path'] for file in FILES}
            assert data['contract'] == RESPONSES['analyst']['contract']
        if role == 'reviewer':
            reviews.append(data['files'])
        return json.dumps(RESPONSES[role])

    attempts = []

    def validate(files):
        attempts.append(files)
        if len(attempts) == 1:
            raise e2b_runtime.E2BError('root_failed')
        return {'ok': True, 'runtime': 'e2b', 'health_status': 200, 'sandbox_id': 'e2b-health'}

    monkeypatch.setattr(e2b_runtime, 'role_session', role_session)
    monkeypatch.setattr(e2b_runtime, 'validate', validate)
    monkeypatch.setattr(model, 'complete', complete)
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        task = client.post('/api/tasks', json={**PAYLOAD, 'model_provider':'openai'}).json()
        Pipeline(app.state.store).generate(task['id'])
        task = app.state.store.get(task['id'])
    assert task['status'] == 'review'
    assert len(attempts) == 2 and len(repairs) == 1 and 'send_header' in repairs[0]
    assert len(reviews) == 2 and 'errors' not in reviews[-1]
    assert task['self_heal'] == [{'attempt': 1, 'role': 'server', 'error': str(e2b_runtime.E2BError('root_failed')),
                                  'status': 'repaired'}]


def test_self_heal_gives_up_after_limit(tmp_path, monkeypatch):
    import pytest
    from factory import e2b_runtime, model, pipeline

    @contextmanager
    def role_session(role):
        class Worker:
            sandbox_id = f'e2b-{role}'

            def check(self, result, files=None):
                pass
        yield Worker()

    def complete(provider, system, data, *, local_tokens, schema):
        role = next(role for role in RESPONSES if instructions(role, 'standard') == system)
        return json.dumps(RESPONSES[role])

    calls = []

    def validate(files):
        calls.append(1)
        raise e2b_runtime.E2BError('health_failed')

    monkeypatch.setattr(e2b_runtime, 'role_session', role_session)
    monkeypatch.setattr(e2b_runtime, 'validate', validate)
    monkeypatch.setattr(model, 'complete', complete)
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        task = client.post('/api/tasks', json={**PAYLOAD, 'model_provider':'openai'}).json()
        with pytest.raises(e2b_runtime.E2BError):
            Pipeline(app.state.store).generate(task['id'])
        repairs = app.state.store.get(task['id'])['self_heal']
    assert len(calls) == pipeline.MAX_SELF_HEAL + 1
    assert [r['status'] for r in repairs] == ['repaired', 'failed']


def test_local_model_retries_a_dropped_connection(monkeypatch):
    from factory import model

    monkeypatch.setenv('FACTORY_LLM_BASE_URL', 'http://127.0.0.1:11436/v1')
    monkeypatch.setattr(model, 'RETRY_DELAY', 0)
    real_client = httpx.Client
    calls = []

    def flaky(request):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError('model restarting', request=request)
        if len(calls) == 2:
            return httpx.Response(502, json={'error': 'bad gateway'})
        return httpx.Response(200, json={'message': {'content': '{"ok":true}'}})

    monkeypatch.setattr(model.httpx, 'Client',
                        lambda **options: real_client(transport=httpx.MockTransport(flaky), **options))
    assert json.loads(model.complete('ollama', 'Return JSON', {}))['ok'] is True
    assert len(calls) == 3


def test_model_gives_up_after_retries(monkeypatch):
    import pytest
    from factory import model

    monkeypatch.setenv('FACTORY_LLM_BASE_URL', 'http://127.0.0.1:11436/v1')
    monkeypatch.setattr(model, 'RETRY_DELAY', 0)
    real_client = httpx.Client
    calls = []

    def down(request):
        calls.append(1)
        raise httpx.ConnectError('down', request=request)

    monkeypatch.setattr(model.httpx, 'Client',
                        lambda **options: real_client(transport=httpx.MockTransport(down), **options))
    with pytest.raises(RuntimeError, match='Модель не вернула ответ'):
        model.complete('ollama', 'Return JSON', {})
    assert len(calls) == model.ATTEMPTS


def test_codex_provider_runs_codex_exec_in_an_empty_directory(monkeypatch, tmp_path):
    import subprocess
    from factory import model
    from agent_runtime.swarm_worker import ROLE_SCHEMAS

    calls = []

    def run(args, **options):
        calls.append((args, options))
        assert options['stdin'] is subprocess.DEVNULL
        assert not list(__import__('pathlib').Path(options['cwd']).glob('*.py'))
        output = args[args.index('-o') + 1]
        __import__('pathlib').Path(output).write_text('```json\n{"approved":true,"errors":[]}\n```')
        return subprocess.CompletedProcess(args, 0, b'', b'')

    monkeypatch.setattr(model.subprocess, 'run', run)
    monkeypatch.setattr(model, 'codex_binary', lambda: '/usr/bin/codex')
    raw = model.complete('codex', 'Review', {'files': {}}, schema=ROLE_SCHEMAS['reviewer'])
    assert json.loads(raw) == {'approved': True, 'errors': []}
    args = calls[0][0]
    assert args[:2] == ['/usr/bin/codex', 'exec'] and '--output-schema' in args
    assert '--sandbox' in args and args[args.index('--sandbox') + 1] == 'read-only'


def test_codex_skips_schemas_that_strict_mode_rejects(monkeypatch):
    import subprocess
    from factory import model
    from agent_runtime.swarm_worker import ROLE_SCHEMAS

    seen = []

    def run(args, **options):
        seen.append('--output-schema' in args)
        __import__('pathlib').Path(args[args.index('-o') + 1]).write_text('{"contract":{}}')
        return subprocess.CompletedProcess(args, 0, b'', b'')

    monkeypatch.setattr(model.subprocess, 'run', run)
    monkeypatch.setattr(model, 'codex_binary', lambda: '/usr/bin/codex')
    model.complete('codex', 'Plan', {}, schema=ROLE_SCHEMAS['analyst'])
    model.complete('codex', 'Code', {}, schema=ROLE_SCHEMAS['server'])
    assert seen == [False, True]
    assert model.generation_slot('codex').__class__.__name__ == 'nullcontext'
