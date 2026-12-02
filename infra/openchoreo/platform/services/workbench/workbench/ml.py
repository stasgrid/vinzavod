"""Controlled MLflow registry boundary; only this platform's iris model is loadable."""
import os
from datetime import datetime, timezone
from pathlib import Path
import tempfile

MODEL_NAME = 'iris-classifier'
EXPERIMENT_NAME = 'platform-iris'
OWNER = 'workbench-iris-v1'


def configure(settings):
    import mlflow
    os.environ['MLFLOW_TRACKING_USERNAME'] = settings.mlflow_tracking_username
    os.environ['MLFLOW_TRACKING_PASSWORD'] = settings.mlflow_tracking_password
    os.environ['MLFLOW_HTTP_REQUEST_TIMEOUT'] = '10'
    os.environ['MLFLOW_HTTP_REQUEST_MAX_RETRIES'] = '1'
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    mlflow.set_registry_uri(settings.mlflow_tracking_uri)
    return mlflow.tracking.MlflowClient(tracking_uri=settings.mlflow_tracking_uri, registry_uri=settings.mlflow_tracking_uri)


def train_model(settings, seed, n_estimators):
    import mlflow
    import mlflow.sklearn
    from mlflow.models import infer_signature
    from sklearn.datasets import load_iris
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.metrics import accuracy_score, f1_score
    from sklearn.model_selection import train_test_split

    client = configure(settings)
    mlflow.set_experiment(EXPERIMENT_NAME)
    data = load_iris()
    train_x, test_x, train_y, test_y = train_test_split(data.data, data.target, test_size=.25, random_state=42, stratify=data.target)
    with mlflow.start_run(run_name=f'iris-seed-{seed}') as run:
        mlflow.set_tags({'workbench.owner': OWNER, 'workbench.dataset': 'sklearn-iris'})
        mlflow.log_params({'seed': seed, 'n_estimators': n_estimators, 'split_seed': 42, 'test_size': .25})
        model = RandomForestClassifier(n_estimators=n_estimators, random_state=seed, n_jobs=1)
        model.fit(train_x, train_y)
        predicted = model.predict(test_x)
        metrics = {'accuracy': float(accuracy_score(test_y, predicted)), 'f1': float(f1_score(test_y, predicted, average='macro'))}
        mlflow.log_metrics(metrics)
        info = mlflow.sklearn.log_model(model, name='model', signature=infer_signature(train_x, model.predict(train_x)), input_example=train_x[:2], skops_trusted_types=['sklearn.tree._tree.Tree'])
        version = mlflow.register_model(info.model_uri, MODEL_NAME)
        client.set_model_version_tag(MODEL_NAME, version.version, 'workbench.owner', OWNER)
        client.set_tag(run.info.run_id, 'workbench.model_version', str(version.version))
        return {'run_id': run.info.run_id, 'model_version': str(version.version), 'metrics': metrics}


def experiments(settings):
    client = configure(settings)
    experiment = client.get_experiment_by_name(EXPERIMENT_NAME)
    if not experiment:
        return []
    return [{'run_id': run.info.run_id, 'name': run.data.tags.get('mlflow.runName', ''), 'status': run.info.status,
             'metrics': run.data.metrics, 'params': run.data.params,
             'model_version': run.data.tags.get('workbench.model_version'),
             'created_at': datetime.fromtimestamp(run.info.start_time / 1000, timezone.utc).isoformat()}
            for run in client.search_runs([experiment.experiment_id], "tags.`workbench.owner` = '" + OWNER + "'", max_results=100)]


def models(settings):
    client = configure(settings)
    result = []
    for model in client.search_model_versions(f"name='{MODEL_NAME}'", max_results=100):
        if model.tags.get('workbench.owner') == OWNER:
            result.append({'name': model.name, 'version': str(model.version), 'run_id': model.run_id,
                           'aliases': list(getattr(model, 'aliases', []) or [])})
    return sorted(result, key=lambda model: int(model['version']), reverse=True)


def predict(settings, features, version):
    import mlflow.sklearn
    import numpy as np
    from fastapi import HTTPException
    client = configure(settings)
    if version is None:
        versions = models(settings)
        if not versions:
            raise HTTPException(409, 'Train an iris classifier before prediction')
        version = versions[0]['version']
    try:
        model_version = client.get_model_version(MODEL_NAME, version)
        run = client.get_run(model_version.run_id)
    except Exception:
        raise HTTPException(404, 'Registered iris model version not found') from None
    if model_version.tags.get('workbench.owner') != OWNER or run.data.tags.get('workbench.owner') != OWNER:
        raise HTTPException(409, 'Only platform-trained iris models are available for prediction')
    # User input never reaches an artifact URI. The configured, authenticated registry
    # resolves this fixed model name after ownership validation.
    import skops.io
    import yaml
    from sklearn.ensemble import RandomForestClassifier
    with tempfile.TemporaryDirectory(prefix='iris-model-') as destination:
        downloaded = mlflow.artifacts.download_artifacts(artifact_uri=f'models:/{MODEL_NAME}/{version}',
                                                        dst_path=destination, tracking_uri=settings.mlflow_tracking_uri)
        root = Path(downloaded).resolve()
        metadata = yaml.safe_load((root / 'MLmodel').read_text())['flavors']['sklearn']
        artifact = (root / metadata['pickled_model']).resolve()
        if metadata.get('serialization_format') != 'skops' or not artifact.is_relative_to(root):
            raise HTTPException(409, 'Only the platform skops model format is supported')
        # Fixed reviewed allowlist; never trust types or code named by an artifact.
        model = skops.io.load(artifact, trusted=['sklearn.tree._tree.Tree'])
        if type(model) is not RandomForestClassifier or model.n_features_in_ != 4:
            raise HTTPException(409, 'Registered artifact is not the platform iris classifier')
        predicted = int(model.predict(np.asarray([features]))[0])
        probabilities = [float(value) for value in model.predict_proba(np.asarray([features]))[0]]
    return {'prediction': predicted, 'label': ['setosa', 'versicolor', 'virginica'][predicted],
            'probabilities': probabilities, 'model_version': str(version)}
