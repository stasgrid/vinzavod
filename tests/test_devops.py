import json

import pytest

from factory import devops
from factory.store import Store

HEALTHY = {'deployed': True, 'tests_passed': True, 'release_binding_ready': True,
           'pods_ready': 1, 'pod_restarts': 0, 'live_health': 200}


def review_task(store):
    task = store.create('Демо', 'Сервис', 'demo', execution_mode='swarm', autopilot=True)
    files = [{'path':'app.py', 'content':'print(1)'}]
    return store.update(task['id'], status='review', files=files,
                        validation={'runtime':'kata-clh','ok':True,'health_status':200,'root_status':200,
                                    'sandbox_id':'kata-test','sha256':devops.source_digest(files)},
                        swarm=[{'id': 'reviewer', 'status': 'done'}])


def test_gate_requires_reviewer_and_kata_evidence_for_current_sources(tmp_path):
    task = review_task(Store(tmp_path))
    assert devops.gate_errors(task) == []
    assert devops.gate_errors({**task, 'swarm': [{'id': 'reviewer', 'status': 'failed'}]})
    assert devops.gate_errors({**task, 'validation': {'ok': False}})
    for invalid in [{'runtime':'e2b'},{'root_status':503},{'health_status':500},{'sandbox_id':''},{'sha256':''}]:
        assert devops.gate_errors({**task, 'validation':{**task['validation'], **invalid}})
    assert devops.gate_errors({**task, 'files':[{'path':'app.py','content':'print(2)'}]})
    assert devops.gate_errors({**task, 'status': 'generating'})


def test_policy_overrides_model_promotion(monkeypatch):
    monkeypatch.setattr(devops.model, 'complete',
                        lambda *a, **k: json.dumps({'decision': 'promote', 'reason': 'ок'}))
    verdict = devops.decide('ollama', 'development', 'staging', {**HEALTHY, 'live_health': 'error'})
    assert verdict['decision'] == 'hold' and verdict['by'] == 'policy'
    assert devops.decide('ollama', 'development', 'staging', HEALTHY) == {
        'decision': 'promote', 'reason': 'ок', 'by': 'model'}


def test_model_failure_falls_back_to_policy(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError('down')
    monkeypatch.setattr(devops.model, 'complete', broken)
    assert devops.decide('ollama', 'a', 'b', HEALTHY)['decision'] == 'promote'
    assert devops.decide('ollama', 'a', 'b', {})['decision'] == 'hold'


class FakePipeline:
    def __init__(self, store):
        self.store, self.calls = store, []

    def build_and_deploy(self, id, env):
        self.calls.append(('build', env))
        self.store.update(id, component='demo-x', image='img')
        self.deploy(id, env)

    def deploy(self, id, env):
        self.calls.append(('deploy', env))
        with self.store.lock:
            task = self.store.get(id)
            task['deployments'].append({'environment': env, 'status': 'running', 'namespace': 'ns',
                                        'release': 'r1', 'tests_passed': True})
            task['status'] = 'running'
            self.store.save(task)


def test_run_releases_to_production(tmp_path, monkeypatch):
    store = Store(tmp_path)
    task = review_task(store)
    monkeypatch.setattr(devops, 'evidence', lambda task, env: {'environment': env, **HEALTHY})
    monkeypatch.setattr(devops.model, 'complete',
                        lambda *a, **k: json.dumps({'decision': 'promote', 'reason': 'зелёное'}))
    pipeline = FakePipeline(store)
    devops.DevOpsAgent(pipeline).run(task['id'])
    assert [c for c in pipeline.calls if c[0] == 'deploy'] == [
        ('deploy', 'development'), ('deploy', 'staging'), ('deploy', 'production')]
    result = store.get(task['id'])
    assert result['approved_by'] == 'devops-agent'
    assert result['devops'][-1]['step'] == 'Рабочая среда'
    assert result['swarm'][-1] == {**result['swarm'][-1], 'id': 'devops', 'status': 'done'}


def test_run_holds_unhealthy_release(tmp_path, monkeypatch):
    store = Store(tmp_path)
    task = review_task(store)
    monkeypatch.setattr(devops, 'evidence', lambda task, env: {'environment': env, **HEALTHY, 'pod_restarts': 5})
    def broken(*a, **k):
        raise RuntimeError('down')
    monkeypatch.setattr(devops.model, 'complete', broken)
    pipeline = FakePipeline(store)
    with pytest.raises(devops.ReleaseHeld):
        devops.DevOpsAgent(pipeline).run(task['id'])
    assert ('deploy', 'staging') not in pipeline.calls
    assert store.get(task['id'])['swarm'][-1]['status'] == 'failed'


def test_gate_hold_keeps_task_in_review(tmp_path):
    store = Store(tmp_path)
    task = review_task(store)
    store.update(task['id'], swarm=[{'id': 'reviewer', 'status': 'failed'}])
    pipeline = FakePipeline(store)
    assert devops.DevOpsAgent(pipeline).run(task['id']) is False
    result = store.get(task['id'])
    assert result['status'] == 'review' and not result.get('approved_at')
    assert pipeline.calls == []
    assert result['devops'][-1]['decision'] == 'hold'


def test_deploy_failure_is_recorded_per_environment(tmp_path, monkeypatch):
    store = Store(tmp_path)
    task = review_task(store)
    monkeypatch.setattr(devops, 'evidence', lambda task, env: {'environment': env, **HEALTHY})
    monkeypatch.setattr(devops.model, 'complete',
                        lambda *a, **k: json.dumps({'decision': 'promote', 'reason': 'ок'}))

    class Broken(FakePipeline):
        def deploy(self, id, env):
            if env == 'staging':
                raise RuntimeError('ReleaseBinding не готов')
            super().deploy(id, env)

    with pytest.raises(RuntimeError):
        devops.DevOpsAgent(Broken(store)).run(task['id'])
    assert store.get(task['id'])['deployment_errors'] == {'staging': 'ReleaseBinding не готов'}


def test_unhealthy_production_is_not_reported_done(tmp_path, monkeypatch):
    store = Store(tmp_path)
    task = review_task(store)
    monkeypatch.setattr(devops, 'evidence', lambda task, env: {
        'environment': env, **HEALTHY, **({'live_health': 'error'} if env == 'production' else {})})
    monkeypatch.setattr(devops.model, 'complete',
                        lambda *a, **k: json.dumps({'decision': 'promote', 'reason': 'ок'}))
    with pytest.raises(devops.ReleaseHeld):
        devops.DevOpsAgent(FakePipeline(store)).run(task['id'])
    result = store.get(task['id'])
    assert result['devops'][-1]['decision'] == 'hold'
    assert result['swarm'][-1]['status'] == 'failed'
