import json
import os
import subprocess
import sys


def environment(settings, mlflow_server):
    env = dict(os.environ)
    for key, value in settings.model_dump().items():
        if key.startswith('mlflow_'):
            env[key.upper()] = str(value)
        else:
            env.pop(key.upper(), None)
    env['MLFLOW_TRACKING_URI'] = mlflow_server
    env['PYTHONPATH'] = os.path.abspath('services/workbench')
    return env


def test_training_cli_registers_reproducible_real_iris_models(settings, mlflow_server):
    results = []
    for seed in (42, 43):
        result = subprocess.run([sys.executable, '-m', 'workbench.train', '--seed', str(seed), '--n-estimators', '10'],
                                env=environment(settings, mlflow_server), capture_output=True, text=True, timeout=120)
        assert result.returncode == 0, result.stderr
        payload = json.loads(result.stdout)
        assert payload['run_id'] and payload['model_version']
        assert .85 <= payload['metrics']['accuracy'] <= 1
        assert .85 <= payload['metrics']['f1'] <= 1
        results.append(payload)
    assert results[0]['run_id'] != results[1]['run_id']
    assert results[0]['model_version'] != results[1]['model_version']


def test_http_training_job_experiments_models_and_safe_prediction(settings, mlflow_server):
    import time
    from fastapi.testclient import TestClient
    from workbench.app import create_app
    settings = settings.model_copy(update={'mlflow_tracking_uri': mlflow_server})
    with TestClient(create_app(settings)) as client:
        client.headers['Authorization'] = 'Bearer test-platform-token-not-production'
        assert client.post('/api/train', json={'n_estimators': 500}).status_code == 422
        response = client.post('/api/train', json={'seed': 42, 'n_estimators': 10})
        assert response.status_code == 202, response.text
        identifier = response.json()['job_id']
        assert client.post('/api/train', json={}).status_code == 409
        for _ in range(200):
            job = client.get('/api/jobs/' + identifier).json()
            if job['status'] in ('succeeded', 'failed'):
                break
            time.sleep(.1)
        assert job['status'] == 'succeeded', job
        assert job['run_id'] and job['error'] is None
        runs = client.get('/api/experiments').json()['runs']
        assert any(run['run_id'] == job['run_id'] and run['metrics']['accuracy'] >= .85 for run in runs)
        models = client.get('/api/models').json()['models']
        version = next(model['version'] for model in models if model['run_id'] == job['run_id'])
        prediction = client.post('/api/predict', json={'features': [5.1, 3.5, 1.4, .2], 'version': version})
        assert prediction.status_code == 200, prediction.text
        assert prediction.json()['prediction'] == 0 and prediction.json()['label'] == 'setosa'
        assert len(prediction.json()['probabilities']) == 3
        assert .99 <= sum(prediction.json()['probabilities']) <= 1.01
        assert client.post('/api/predict', json={'features': [1, 2, 3, 4], 'version': 'http://evil.invalid/model.pkl'}).status_code == 422
        from mlflow.tracking import MlflowClient
        foreign = MlflowClient(tracking_uri=mlflow_server).create_model_version('iris-classifier',
                  source='runs:/' + job['run_id'] + '/untrusted', run_id=job['run_id'])
        assert client.post('/api/predict', json={'features': [1, 2, 3, 4], 'version': str(foreign.version)}).status_code == 409
    from workbench.serving import create_app as create_serving
    from workbench.settings import ServingSettings
    serving = ServingSettings(**{key: value for key, value in settings.model_dump().items()
                               if key.startswith('mlflow_') or key in ('platform_token', 'session_secret', 'base_path')})
    with TestClient(create_serving(serving)) as client:
        assert client.get('/health').status_code == 200
        assert client.get('/ready').status_code == 200
        assert client.post('/api/predict', json={'features': [5.1, 3.5, 1.4, .2]}).status_code == 401
        client.headers['Authorization'] = 'Bearer test-platform-token-not-production'
        assert client.post('/api/predict', json={'features': [5.1, 3.5, 1.4, .2], 'version': version}).json()['label'] == 'setosa'
        assert '/api/predict' in client.get('/openapi.json').json()['paths']

    # A new process/server view must preserve the job record.
    with TestClient(create_app(settings)) as client:
        client.headers['Authorization'] = 'Bearer test-platform-token-not-production'
        assert client.get('/api/jobs/' + identifier).json()['run_id'] == job['run_id']


def test_failed_training_job_has_sanitized_persistent_error(authorized):
    import time
    response = authorized.post('/api/train', json={'n_estimators': 1})
    assert response.status_code == 202
    identifier = response.json()['job_id']
    for _ in range(200):
        job = authorized.get('/api/jobs/' + identifier).json()
        if job['status'] == 'failed':
            break
        time.sleep(.1)
    assert job['status'] == 'failed' and job['run_id'] is None
    assert 'http://' not in job['error'] and 'test-password' not in job['error']
    assert authorized.get('/api/jobs/missing').status_code == 404
