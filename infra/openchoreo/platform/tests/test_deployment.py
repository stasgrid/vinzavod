import unittest

from deploy.render import infrastructure_types, projects


class PlatformDeploymentTests(unittest.TestCase):
    def test_catalog_has_three_real_projects_and_all_local_environments(self):
        manifests = projects()
        self.assertEqual({x['metadata']['name'] for x in manifests if x['kind'] == 'Project'}, {'ai-lab', 'ml-lab', 'developer-hub'})
        bindings = [x for x in manifests if x['kind'] == 'ProjectReleaseBinding']
        self.assertEqual(len(bindings), 9)
        self.assertEqual({x['spec']['environment'] for x in bindings}, {'development', 'staging', 'production'})

    def test_database_has_retained_storage_and_no_demo_superuser(self):
        pg = next(x for x in infrastructure_types() if x['metadata']['name'] == 'ai-pgvector')
        self.assertEqual(pg['spec']['retainPolicy'], 'Retain')
        resources = {x['id']: x['template'] for x in pg['spec']['resources']}
        script = resources['init']['data']['01-init.sh']
        self.assertNotIn('SUPERUSER', script.upper())
        self.assertNotIn("PASSWORD 'demo'", script)
        self.assertIn('CREATE EXTENSION', script)
        self.assertEqual(resources['database']['spec']['persistentVolumeClaimRetentionPolicy']['whenDeleted'], 'Retain')
        self.assertEqual(resources['service']['spec']['type'], 'ClusterIP')
        self.assertIn('secretKeyRef', resources['database']['spec']['template']['spec']['containers'][0]['env'][1]['valueFrom'])


if __name__ == '__main__':
    unittest.main()


def test_runtime_deploy_installs_matching_workflow_before_components(tmp_path, monkeypatch):
    import importlib
    import json
    deployment = importlib.import_module('deploy.apply')
    generated = tmp_path / 'generated'
    generated.mkdir()
    runtime_file = generated / 'runtime.json'
    runtime_file.write_text(json.dumps({'mlflow_url': 'http://mlflow.internal:5000',
                                       'namespaces': {'ai-lab': 'ai', 'ml-lab': 'ml'}}))
    monkeypatch.setattr(deployment, 'ROOT', tmp_path)
    applied, events = [], []

    def apply(objects):
        for item in objects:
            applied.append(item)
            events.append((item['kind'], item['metadata']['name']))
            if item['kind'] == 'Component' and item['metadata']['name'] == 'model-serving':
                assert ('ClusterWorkflow', 'ml-train-evaluate') in events, 'Workflow must exist before its consumer'

    monkeypatch.setattr(deployment, 'apply', apply)
    monkeypatch.setattr(deployment, 'wait_ready', lambda *args, **kwargs: None)
    monkeypatch.setattr(deployment, 'component_url', lambda name, namespace: 'http://' + name + '.localhost:19080')
    monkeypatch.setattr(deployment, 'get', lambda *args, **kwargs: {'spec': {'container': {'image': 'unused'}}})
    monkeypatch.setattr(deployment, 'kube', lambda *args, **kwargs: '')
    image = 'registry.local/platform@sha256:' + 'a' * 64
    deployment.deploy_runtime(image)
    workflow = next(item for item in applied if item['kind'] == 'ClusterWorkflow')
    assert workflow['spec']['runTemplate']['spec']['templates'][0]['container']['image'] == image
    workloads = [item for item in applied if item['kind'] == 'Workload' and item['metadata']['name'] != 'ollama']
    assert workloads and all(item['spec']['container']['image'] == image for item in workloads)
    # A subsequent update must advance the workflow together with the runtime.
    applied.clear()
    events.clear()
    next_image = 'registry.local/platform@sha256:' + 'b' * 64
    deployment.deploy_runtime(next_image)
    workflow = next(item for item in applied if item['kind'] == 'ClusterWorkflow')
    assert workflow['spec']['runTemplate']['spec']['templates'][0]['container']['image'] == next_image
    assert json.loads(runtime_file.read_text())['application_image'] == next_image
