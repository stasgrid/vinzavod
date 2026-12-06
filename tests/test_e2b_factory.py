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


def test_status_shows_actual_kata_capacity_and_openchoreo_controller(monkeypatch):
    from factory import cluster, kata_runtime, model, release_harness

    replicas = 0
    pool = {'configured':None, 'available':None, 'ready_replicas':None}
    monkeypatch.setattr(cluster, '_cached', {'at':0, 'value':None})
    monkeypatch.setattr(cluster, 'read_status', lambda path, default: default)
    monkeypatch.setattr(model, 'local_available', lambda: True)
    monkeypatch.setattr(kata_runtime, 'readiness', lambda: pool.copy())

    def kube(*arguments, **kwargs):
        if arguments[:2] == ('get','nodes'):
            return json.dumps({'items':[{'status':{'conditions':[{'type':'Ready','status':'True'}]}}]})
        assert arguments[:3] == ('get','deployment','controller-manager')
        return json.dumps({'metadata':{'generation':1},'status':{'observedGeneration':1,'availableReplicas':replicas}})

    monkeypatch.setattr(cluster, 'kube', kube)
    for configured, capacity, expected_state in [
        (None,None,'unknown'), (False,0,'unavailable'), (True,0,'pending'), (True,1,'ready'),
    ]:
        pool.update(configured=configured, available=capacity > 0 if capacity is not None else None,
                    ready_replicas=capacity)
        status = cluster.status()
        kata = status['kata']
        assert all(kata[k] == v for k,v in pool.items())
        assert kata['detail']
        components = {component['name']:component['status'] for component in status['components']}
        assert components['Kata Agent Sandbox'] == expected_state
        assert 'E2B' not in components
        assert release_harness.readiness()['kata_ready_replicas'] == capacity
        assert status['deployment']['available'] is False
    replicas = 1
    cluster._cached['at'] = 0
    assert cluster.status()['deployment']['available'] is True


def test_new_tasks_require_kata_and_start_without_e2b(tmp_path, monkeypatch):
    from factory import e2b_runtime, kata_runtime, model

    available = False
    monkeypatch.setattr(kata_runtime, 'configured', lambda: available)
    monkeypatch.setattr(e2b_runtime, 'configured', lambda: False)
    monkeypatch.setattr(model.qwen_role, 'available', lambda: True)
    monkeypatch.setattr(Pipeline, 'generate', lambda self, task_id: None)
    app = create_app(tmp_path)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        draft = client.post('/api/tasks', json={**PAYLOAD, 'start':False}).json()
        assert draft['agent_runtime'] == 'kata-clh'
        assert draft['execution_mode'] == 'swarm'
        path = f"/api/tasks/{draft['id']}/start"
        assert client.post(path, json={}).status_code == 503
        assert client.post('/api/tasks', json=PAYLOAD).status_code == 503
        assert app.state.store.get(draft['id'])['status'] == 'draft'
        assert len(app.state.store.list()) == 1
        available = True
        assert client.post(path, json={}).status_code == 200
        assert client.post('/api/tasks', json=PAYLOAD).status_code == 201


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
    from factory import kata_runtime, model

    closed = []
    concurrent = Barrier(2, timeout=5)
    checks = []

    @contextmanager
    def role_session(role):
        class Worker:
            sandbox_id = f'kata-{role}'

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

    def validate(files, *, on_progress=None):
        assert checks[0] == 'analyst'
        assert set(checks) == set(closed) == set(RESPONSES)
        assert files == FILES
        return {'ok': True, 'runtime': 'kata-clh', 'health_status': 200, 'root_status':200, 'sandbox_id': 'kata-health'}

    monkeypatch.setattr(kata_runtime, 'role_session', role_session)
    monkeypatch.setattr(kata_runtime, 'validate', validate)
    monkeypatch.setattr(model, 'complete', complete)
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        task = client.post('/api/tasks', json={**PAYLOAD, 'model_provider':'openai'}).json()
        Pipeline(app.state.store).generate(task['id'])
        task = app.state.store.get(task['id'])
        assert task['status'] == 'review'
        assert task['agent']['name'] == 'Kata'
        assert task['validation']['sandbox_id'] == 'kata-health'
        assert {item['sandbox_id'] for item in task['swarm']} == {f'kata-{role}' for role in RESPONSES}
        assert (tmp_path / task['id'] / 'workspace' / 'Dockerfile').is_file()


def test_runtime_failure_triggers_server_self_heal(tmp_path, monkeypatch):
    from factory import kata_runtime, model

    @contextmanager
    def role_session(role):
        class Worker:
            sandbox_id = f'kata-{role}'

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

    def validate(files, *, on_progress=None):
        attempts.append(files)
        if len(attempts) == 1:
            raise kata_runtime.KataError('root_failed')
        return {'ok': True, 'runtime': 'kata-clh', 'health_status': 200, 'root_status':200, 'sandbox_id': 'kata-health'}

    monkeypatch.setattr(kata_runtime, 'role_session', role_session)
    monkeypatch.setattr(kata_runtime, 'validate', validate)
    monkeypatch.setattr(model, 'complete', complete)
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        task = client.post('/api/tasks', json={**PAYLOAD, 'model_provider':'openai'}).json()
        Pipeline(app.state.store).generate(task['id'])
        task = app.state.store.get(task['id'])
    assert task['status'] == 'review'
    assert len(attempts) == 2 and len(repairs) == 1 and 'send_header' in repairs[0]
    assert len(reviews) == 2 and 'errors' not in reviews[-1]
    assert task['self_heal'] == [{'attempt': 1, 'role': 'server', 'error': str(kata_runtime.KataError('root_failed')),
                                  'status': 'repaired'}]


def test_self_heal_gives_up_after_limit(tmp_path, monkeypatch):
    import pytest
    from factory import kata_runtime, model, pipeline

    @contextmanager
    def role_session(role):
        class Worker:
            sandbox_id = f'kata-{role}'

            def check(self, result, files=None):
                pass
        yield Worker()

    def complete(provider, system, data, *, local_tokens, schema):
        role = next(role for role in RESPONSES if instructions(role, 'standard') == system)
        return json.dumps(RESPONSES[role])

    calls = []

    def validate(files, *, on_progress=None):
        calls.append(1)
        raise kata_runtime.KataError('health_failed')

    monkeypatch.setattr(kata_runtime, 'role_session', role_session)
    monkeypatch.setattr(kata_runtime, 'validate', validate)
    monkeypatch.setattr(model, 'complete', complete)
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        task = client.post('/api/tasks', json={**PAYLOAD, 'model_provider':'openai'}).json()
        with pytest.raises(kata_runtime.KataError):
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


def test_kata_attempt_replaces_previous_evidence_and_survives_restart(tmp_path, monkeypatch):
    import pytest
    from factory import kata_runtime

    app = create_app(tmp_path, start_workers=False)
    store = app.state.store
    task_id = store.create('Kata', 'Kata', 'kata')['id']
    files = [{'path':'app.py', 'content':'print(1)'}]
    attempts = []

    def validate(_files, *, on_progress):
        check = store.get(task_id)['kata_check']
        assert check['events'] == [] and 'kernel' not in check and 'pod' not in check
        attempts.append(check['id'])
        claim = 'claim-' + str(len(attempts))
        on_progress('requesting', claim=claim)
        on_progress('waiting')
        on_progress('assigned', pod=claim + '-pod')
        on_progress('checking', node='kata-node')
        check = store.get(task_id)['kata_check']
        assert check['status'] == 'running' and check['claim'] == claim
        assert [e['phase'] for e in check['events']] == ['requesting','waiting','assigned','checking']
        if len(attempts) == 2:
            raise kata_runtime.KataError('root_failed', 'GET / вернул HTTP 503.', health_status=200, root_status=503)
        return {'ok':True, 'runtime':'kata-clh', 'sandbox_id':claim + '-pod', 'kernel':'first',
                'health_status':200, 'root_status':200}

    monkeypatch.setattr(kata_runtime, 'validate', validate)
    pipeline = Pipeline(store)
    pipeline.validate_task_sources(task_id, files)
    assert store.get(task_id)['kata_check']['status'] == 'passed'
    with pytest.raises(kata_runtime.KataError, match='HTTP 503'):
        pipeline.validate_task_sources(task_id, files)
    check = store.get(task_id)['kata_check']
    assert len(set(attempts)) == 2 and 'kernel' not in check
    assert (check['status'],check['pod'],check['root_status']) == ('failed','claim-2-pod',503)
    assert check['events'][-1]['phase'] == 'failed' and check['error'] == 'GET / вернул HTTP 503.'
    store.update(task_id, status='review', kata_check={'id':'third','status':'running','pod':'interrupted-pod',
                                                      'events':[{'phase':'checking','time':check['events'][0]['time']}]})
    with TestClient(create_app(tmp_path)):
        interrupted = store.get(task_id)['kata_check']
        assert interrupted['interrupted'] and interrupted['status'] == 'failed'
        assert interrupted['pod'] == 'interrupted-pod' and interrupted['events'][-1]['phase'] == 'failed'
