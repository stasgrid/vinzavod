from datetime import datetime
from threading import Event, Lock, Thread, local
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from agent_runtime import sandbox
from factory import parallel_checks
from factory.app import create_app
from factory.pipeline import Pipeline


def test_task_selects_openai_for_kata(tmp_path):
    from factory.model import openai_name
    app = create_app(tmp_path, start_workers=False)
    payload = {'title': 'Демо', 'prompt': 'Сервис заявок', 'slug': 'demo'}
    with TestClient(app, base_url='http://127.0.0.1') as client:
        response = client.post('/api/tasks', json={**payload, 'model_provider': 'openai'})
        assert response.status_code == 201
        task = client.get('/api/tasks/' + response.json()['id']).json()
        assert task['model_provider'] == 'openai'
        assert task['agent'] == {'name': 'Kata', 'model': f'openai/{openai_name()}'}
        assert client.post('/api/tasks', json=payload).json()['model_provider'] == 'qwen4'
        assert client.post('/api/tasks', json={**payload, 'model_provider': 'unknown'}).status_code == 422


def test_task_persistence_and_review_gate(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app,base_url='http://127.0.0.1') as client:
        response = client.post('/api/tasks', json={'title':'Заявки','prompt':'Сервис заявок','slug':'requests'})
        assert response.status_code == 201
        task = response.json()
        assert task['status'] == 'queued'
        assert client.post(f"/api/tasks/{task['id']}/approve", json={}).status_code == 409
        assert client.post(f"/api/tasks/{task['id']}/deploy", json={'environment':'production'}).status_code == 409
    with TestClient(create_app(tmp_path, start_workers=False),base_url='http://127.0.0.1') as client:
        assert client.get('/api/tasks').json()[0]['id'] == task['id']


def test_reject_invalid_slug_and_cross_origin_mutation(tmp_path):
    with TestClient(create_app(tmp_path, start_workers=False),base_url='http://127.0.0.1') as client:
        assert client.post('/api/tasks', json={'title':'x','prompt':'x','slug':'../../tmp'}).status_code == 422
        assert client.post('/api/tasks',headers={'Origin':'https://attacker.example'},json={'title':'x','prompt':'x','slug':'valid'}).status_code == 403
        assert client.get('/api/tasks/missing').status_code == 404


def test_busy_worker_rejection_preserves_review_state(tmp_path):
    app=create_app(tmp_path,start_workers=False)
    with TestClient(app,base_url='http://127.0.0.1') as client:
        task=client.post('/api/tasks',json={'title':'x','prompt':'x','slug':'valid'}).json()
        app.state.store.update(task['id'],status='review')
        app.state.active.add(task['id'])
        assert client.post(f"/api/tasks/{task['id']}/approve",json={}).status_code==409
        assert client.get(f"/api/tasks/{task['id']}").json()['status']=='review'


def test_failed_promotion_can_retry_existing_approved_image(tmp_path):
    app=create_app(tmp_path,start_workers=False)
    with TestClient(app,base_url='http://127.0.0.1') as client:
        task=client.post('/api/tasks',json={'title':'x','prompt':'x','slug':'valid','execution_mode':'single'}).json()
        app.state.store.update(task['id'],status='failed',image='factory:x',approved_at='now',
                               deployments=[{'environment':'development','status':'running','tests_passed':True}])
        assert client.post(f"/api/tasks/{task['id']}/deploy",json={'environment':'staging'}).status_code==200


def test_control_portal_rejects_untrusted_host_header(tmp_path):
    with TestClient(create_app(tmp_path,start_workers=False),base_url='http://127.0.0.1') as client:
        assert client.get('/api/tasks',headers={'Host':'attacker.example'}).status_code==400


def test_retry_approved_build_preserves_source_and_review(tmp_path):
    app=create_app(tmp_path,start_workers=False)
    with TestClient(app,base_url='http://127.0.0.1') as client:
        task=client.post('/api/tasks',json={'title':'x','prompt':'x','slug':'valid'}).json()
        from factory.devops import source_digest
        files = [{'path':'app.py','content':'print(1)'}]
        app.state.store.update(task['id'],status='failed',approved_at='reviewed',files=files)
        assert client.post(f"/api/tasks/{task['id']}/retry",json={}).status_code == 409
        app.state.store.update(task['id'], validation={'runtime':'kata-clh','ok':True,'health_status':200,
                              'root_status':200,'sandbox_id':'kata-pod','sha256':source_digest(files)})
        response=client.post(f"/api/tasks/{task['id']}/retry",json={})
        assert response.status_code==200
        assert response.json()['status']=='building'
        assert response.json()['approved_at']=='reviewed'
        assert response.json()['files'][0]['content']=='print(1)'


def seed_parallel_task(app, status='review', **fields):
    task = app.state.store.create('Заявки', 'Сервис заявок', 'requests')
    task.pop('agent_runtime')
    task['agent'] = {'name':'OpenHands','model':'openai/gpt-6-sol'}
    app.state.store.save(task)
    defaults = {
        'status': status,
        'validation': {'ok': True, 'runtime': 'agent-substrate-gvisor', 'health_status': 200},
        'files': [
            {'path': 'app.py', 'content': 'print("test")'},
            {'path': 'Dockerfile', 'content': 'managed build file'},
        ],
    }
    app.state.store.update(task['id'], **(defaults | fields))
    return '/api/tasks/' + task['id']


def finish_archived_batch(app, url, batch=None):
    # Exercise completion of work accepted by a previous version.
    store = app.state.store
    task_id = url.rsplit('/',1)[1]
    if batch is None:
        batch = parallel_checks.new_batch()
    files = [f for f in store.get(task_id)['files'] if f['path'] != 'Dockerfile']
    parallel_checks.run_checks(store, task_id, batch, files)
    return store.update(task_id, parallel_checks=parallel_checks.finish_batch(batch, 'batch_failed'))


def test_archived_batch_finishes_without_interruption_from_rejected_posts(tmp_path, monkeypatch):
    monkeypatch.setenv('FACTORY_SANDBOX_COMMAND', '["trusted-bridge"]')
    allow_checks_to_finish = Event()
    first_four_running = Event()
    lock = Lock()
    calls = []
    running = 0
    peak = 0

    def validate(files):
        nonlocal running, peak
        with lock:
            calls.append(files)
            number = len(calls)
            running += 1
            peak = max(peak, running)
            if running == 4:
                first_four_running.set()
        try:
            assert allow_checks_to_finish.wait(10)
            return {
                'ok': True, 'health_status': 200, 'runtime': 'agent-substrate-gvisor',
                'actor': f'check-{number}', 'diagnostics': 'private',
            }
        finally:
            with lock:
                running -= 1

    monkeypatch.setattr(sandbox, 'validate_in_sandbox', validate)
    build = Mock()
    monkeypatch.setattr(Pipeline, 'build_and_deploy', build)
    app = create_app(tmp_path)
    url = seed_parallel_task(app)
    other = seed_parallel_task(app, status='running')
    with TestClient(app, base_url='http://127.0.0.1') as client:
        batch = parallel_checks.new_batch()
        worker = Thread(target=finish_archived_batch, args=(app,url,batch))
        assert batch['status'] == 'running' and batch['concurrency'] == 4
        assert batch['checks'] == [{'index': i, 'status': 'queued'} for i in range(1, 21)]
        assert datetime.fromisoformat(batch['started_at']).tzinfo is not None
        worker.start()
        try:
            assert first_four_running.wait(5)
            checks = client.get(url).json()['parallel_checks']['checks']
            assert [check['status'] for check in checks].count('running') == 4
            assert [check['status'] for check in checks].count('queued') == 16
            assert client.post(f'{url}/parallel-checks', json={}).status_code == 410
            assert client.post(f'{other}/parallel-checks', json={}).status_code == 410
            assert 'parallel_checks' not in client.get(other).json()
        finally:
            allow_checks_to_finish.set()
            worker.join(timeout=5)
        assert not worker.is_alive()
        finished = client.get(url).json()
        assert finished['status'] == 'review'
        assert not finished.get('approved_at')
        assert finished['deployments'] == []
        build.assert_not_called()
        batch = finished['parallel_checks']
        assert batch['status'] == 'completed'
        assert datetime.fromisoformat(batch['finished_at']).tzinfo is not None
        assert [check['index'] for check in batch['checks']] == list(range(1, 21))
        assert {check['actor'] for check in batch['checks']} == {f'check-{i}' for i in range(1, 21)}
        for check in batch['checks']:
            assert set(check) == {'index', 'status', 'actor', 'health_status', 'elapsed_ms'}
            assert check['status'] == 'passed' and check['health_status'] == 200
            assert isinstance(check['elapsed_ms'], int) and check['elapsed_ms'] >= 0
        assert calls == [[{'path': 'app.py', 'content': 'print("test")'}]] * 20
        assert peak == 4
        assert client.post(f'{url}/approve', json={}).status_code == 200


def test_archived_check_endpoint_rejects_new_batches_and_invalid_payloads(tmp_path, monkeypatch):
    monkeypatch.setenv('FACTORY_SANDBOX_COMMAND', '["trusted-bridge"]')
    validate = Mock()
    monkeypatch.setattr(sandbox, 'validate_in_sandbox', validate)
    app = create_app(tmp_path)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        valid = seed_parallel_task(app)
        assert client.post(f'{valid}/parallel-checks', json={'command': ['other']}).status_code == 422
        assert client.post(f'{valid}/parallel-checks', json={'files': []}).status_code == 422
        assert client.post('/api/tasks/000000000000/parallel-checks', json={}).status_code == 404
        for fields in (
            {'status': 'failed'},
            {'validation': None},
            {'validation': 'unstructured legacy validation'},
            {'validation': {'ok': True, 'runtime': 'docker'}},
            {'validation': {'ok': False, 'runtime': 'agent-substrate-gvisor'}},
            {'files': [{'path': 'Dockerfile', 'content': 'managed build file'}]},
        ):
            url = seed_parallel_task(app, **fields)
            assert client.post(f'{url}/parallel-checks', json={}).status_code == 410
            assert 'parallel_checks' not in client.get(url).json()
        monkeypatch.delenv('FACTORY_SANDBOX_COMMAND')
        assert client.post(f'{valid}/parallel-checks', json={}).status_code == 410
        monkeypatch.setenv('FACTORY_SANDBOX_COMMAND', 'echo unstructured command')
        assert client.post(f'{valid}/parallel-checks', json={}).status_code == 410
        assert 'parallel_checks' not in client.get(valid).json()
    validate.assert_not_called()


def test_archived_check_endpoint_stays_closed_with_disabled_workers(tmp_path, monkeypatch):
    monkeypatch.setenv('FACTORY_SANDBOX_COMMAND', '["trusted-bridge"]')
    validate = Mock()
    monkeypatch.setattr(sandbox, 'validate_in_sandbox', validate)
    app = create_app(tmp_path, start_workers=False)
    url = seed_parallel_task(app)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        assert client.post(f'{url}/parallel-checks', json={}).status_code == 410
        assert 'parallel_checks' not in client.get(url).json()
    validate.assert_not_called()


def test_archived_check_failures_are_sanitized_and_preserved_after_rejected_retry(tmp_path, monkeypatch):
    monkeypatch.setenv('FACTORY_SANDBOX_COMMAND', '["trusted-bridge"]')
    success = {'ok': True, 'health_status': 200, 'runtime': 'agent-substrate-gvisor', 'actor': 'check-good'}
    validate = Mock(side_effect=[
        sandbox.SandboxError('health_timeout', 'app', {'stderr': 'private diagnostics'}),
        sandbox.SandboxError('private-code', 'app', {'stderr': 'private diagnostics'}),
        RuntimeError('another private exception'),
        {**success, 'actor': 'check-bad\nprivate actor data'},
        {**success, 'runtime': 'docker'},
        *[success] * 15,
        *[success] * 20,
    ])
    monkeypatch.setattr(sandbox, 'validate_in_sandbox', validate)
    app = create_app(tmp_path)
    url = seed_parallel_task(app, status='running')
    with TestClient(app, base_url='http://127.0.0.1') as client:
        finish_archived_batch(app, url)
        task = client.get(url).json()
        batch = task['parallel_checks']
        assert task['status'] == 'running'
        assert batch['status'] == 'failed'
        assert len(batch['checks']) == 20
        failed = [check for check in batch['checks'] if check['status'] == 'failed']
        assert sorted(check['error'] for check in failed) == [
            'health_timeout', 'sandbox_failed', 'sandbox_failed', 'unexpected_sandbox_result',
        ]
        assert 'private' not in str(batch)

        response = client.post(f'{url}/parallel-checks', json={})
        assert response.status_code == 410 and 'Kata' in response.json()['detail']
        assert client.get(url).json()['parallel_checks'] == batch
        assert validate.call_count == 20
        finish_archived_batch(app, url)
        retried = client.get(url).json()
        assert retried['status'] == 'running'
        assert retried['parallel_checks']['status'] == 'completed'
        assert len(retried['parallel_checks']['checks']) == 20
        assert validate.call_count == 40


@pytest.mark.parametrize(('category', 'recovers', 'call_count', 'status'), [
    ('infrastructure', True, 40, 'completed'),
    ('runtime', False, 40, 'failed'),
    ('configuration', False, 20, 'failed'),
])
def test_parallel_checks_retry_only_infrastructure_failures_once(
    tmp_path, monkeypatch, category, recovers, call_count, status,
):
    monkeypatch.setenv('FACTORY_SANDBOX_COMMAND', '["trusted-bridge"]')
    worker = local()
    lock = Lock()
    calls = 0

    def validate(files):
        nonlocal calls
        with lock:
            calls += 1
            number = calls
        if recovers and getattr(worker, 'retry', False):
            worker.retry = False
            return {
                'ok': True, 'health_status': 200, 'runtime': 'agent-substrate-gvisor',
                'actor': f'check-fresh-{number}',
            }
        worker.retry = True
        raise sandbox.SandboxError('actor_http_error', category)

    monkeypatch.setattr(sandbox, 'validate_in_sandbox', validate)
    app = create_app(tmp_path)
    url = seed_parallel_task(app)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        finish_archived_batch(app, url)
        batch = client.get(url).json()['parallel_checks']
        assert batch['status'] == status
        assert len(batch['checks']) == 20
        assert calls == call_count
        if recovers:
            assert len({check['actor'] for check in batch['checks']}) == 20
        else:
            assert all(check['error'] == 'actor_http_error' for check in batch['checks'])


def test_parallel_checks_restart_preserves_completed_entries_and_task_state(tmp_path):
    first = create_app(tmp_path, start_workers=False)
    url = seed_parallel_task(first)
    earlier = {'index': 1, 'status': 'passed', 'health_status': 200, 'actor': 'check-first'}
    first.state.store.update(url.rsplit('/', 1)[-1], parallel_checks={
        'status': 'running', 'concurrency': 4, 'started_at': '2026-11-19T00:00:00+00:00',
        'checks': [earlier, {'index': 2, 'status': 'running'}] + [
            {'index': i, 'status': 'queued'} for i in range(3, 21)
        ],
    })

    with TestClient(create_app(tmp_path), base_url='http://127.0.0.1') as client:
        task = client.get(url).json()
        batch = task['parallel_checks']
        assert task['status'] == 'review'
        assert batch['status'] == 'failed'
        assert datetime.fromisoformat(batch['finished_at']).tzinfo is not None
        assert batch['checks'] == [earlier] + [
            {'index': i, 'status': 'failed', 'error': 'interrupted'} for i in range(2, 21)
        ]


def test_swarm_postgres_is_explicit_and_has_no_credential_input(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    request = {'title': 'Заявки', 'prompt': 'Управление заявками', 'slug': 'change-requests'}
    with TestClient(app, base_url='http://127.0.0.1') as client:
        old = client.post('/api/tasks', json=request).json()
        assert old['execution_mode'] == 'swarm'
        assert old['database'] == 'ephemeral'

        response = client.post('/api/tasks', json={
            **request, 'model_provider': 'openai', 'execution_mode': 'swarm', 'database': 'postgres',
        })
        assert response.status_code == 201
        assert response.json()['execution_mode'] == 'swarm'
        assert response.json()['database'] == 'postgres'
        assert 'database_url' not in response.json()

        for invalid in [
            {'execution_mode': 'single', 'database': 'postgres'},
            {'execution_mode': 'many'},
            {'database': 'mysql'},
        ]:
            assert client.post('/api/tasks', json={**request, **invalid}).status_code == 422


def test_draft_waits_for_team_choice_and_can_start_once(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        task = client.post('/api/tasks', json={
            'title': 'Заявки', 'prompt': 'Управление заявками', 'slug': 'change-requests',
            'model_provider': 'openai', 'start': False,
        }).json()
        assert task['status'] == 'draft'
        path = f"/api/tasks/{task['id']}/start"
        profile = {'model_provider': 'openai', 'execution_mode': 'swarm', 'database': 'postgres'}
        response = client.post(path, json=profile)
        assert response.status_code == 200
        assert response.json()['status'] == 'queued'
        assert response.json()['database'] == 'postgres'
        assert client.post(path, json=profile).status_code == 409


def test_swarm_promotion_requires_previous_environment_tests(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    store = app.state.store
    task = store.create('Сервис', 'Задача для команды', 'service', 'openai', execution_mode='swarm')
    task_id = task['id']
    def deployment(env, passed):
        return {'environment': env, 'status': 'running', 'tests_passed': passed}
    store.update(task_id, status='running', image='factory:one', approved_at='now', deployments=[deployment('development', False)])
    with TestClient(app, base_url='http://127.0.0.1') as client:
        path = f'/api/tasks/{task_id}/deploy'
        assert client.post(path, json={'environment': 'staging'}).status_code == 409
        store.update(task_id, deployments=[deployment('development', True)])
        assert client.post(path, json={'environment': 'production'}).status_code == 409
        assert client.post(path, json={'environment': 'staging'}).status_code == 200
        store.update(task_id, status='running', deployments=[deployment('development', True), deployment('staging', True)])
        assert client.post(path, json={'environment': 'production'}).status_code == 200


def test_release_harness_accepts_a_draft_once(tmp_path):
    with TestClient(create_app(tmp_path, start_workers=False), base_url='http://127.0.0.1') as client:
        task = client.post('/api/tasks', json={'title':'Harness', 'slug':'harness-demo',
            'prompt':'Проверить выпуск приложения', 'start':False}).json()
        path = '/api/tasks/' + task['id'] + '/harness'
        response = client.post(path, json={'execution_mode':'swarm'})
        assert response.status_code == 202
        assert response.json()['harness']['status'] == 'running'
        assert client.post(path, json={'execution_mode':'single'}).status_code == 409


def test_harness_uses_existing_postgres_draft_with_a_swarm(tmp_path):
    with TestClient(create_app(tmp_path, start_workers=False), base_url='http://127.0.0.1') as client:
        draft = client.post('/api/tasks', json={'title':'Postgres','prompt':'Сервис заявок',
            'slug':'pg-demo','database':'postgres','execution_mode':'swarm','start':False}).json()
        path = f"/api/tasks/{draft['id']}/harness"
        assert client.post(path, json={'execution_mode':'single'}).status_code == 422
        assert client.get(f"/api/tasks/{draft['id']}").json()['status'] == 'draft'
        response = client.post(path, json={'execution_mode':'swarm'})
        assert response.status_code == 202
        assert response.json()['database'] == 'postgres'
        assert response.json()['agent_runtime'] == 'kata-clh'


@pytest.mark.parametrize('modified_during_check', [False, True])
def test_legacy_evidence_is_rechecked_before_packaging(tmp_path, monkeypatch, modified_during_check):
    from factory import cluster, kata_runtime
    from factory.devops import source_digest

    app = create_app(tmp_path, start_workers=False)
    store = app.state.store
    record = store.create('Архив', 'Ранее созданное приложение', 'past')
    files = [{'path':'app.py', 'content':'print(1)'}]
    legacy = {'runtime':'e2b','ok':True,'health_status':200,'sandbox_id':'old-sandbox'}
    task_id = record['id']
    store.update(task_id, status='review', agent_runtime='e2b', execution_mode='single',
                 files=files, validation=legacy)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        assert client.post(f'/api/tasks/{task_id}/approve').status_code == 200
    calls = []

    def validate(observed, *, on_progress=None):
        assert observed == files
        calls.append('kata')
        if modified_during_check:
            store.update(task_id, files=[{'path':'app.py','content':'print(2)'}])
        return {'runtime':'kata-clh','ok':True,'root_status':200,'health_status':200,'sandbox_id':'kata-pod'}

    def command(args, **kwargs):
        if args[:2] == ['docker','build']:
            calls.append('build')
        return b''

    monkeypatch.setattr(kata_runtime, 'validate', validate)
    monkeypatch.setattr(cluster, 'command', command)
    monkeypatch.setattr(Pipeline, 'deploy', lambda self, id, environment: None)
    if modified_during_check:
        with pytest.raises(RuntimeError, match='Исходники изменились'):
            Pipeline(store).build_and_deploy(task_id,'development')
        assert calls == ['kata']
        assert store.get(task_id)['validation'] == legacy
    else:
        Pipeline(store).build_and_deploy(task_id,'development')
        assert calls == ['kata','build']
        saved = store.get(task_id)
        assert saved['validation_history'] == [legacy]
        assert saved['built_source_sha256'] == saved['validation']['sha256'] == source_digest(files)
