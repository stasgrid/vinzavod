from factory import cluster
from factory.devops import source_digest
from factory.pipeline import Pipeline
from factory.store import Store


def test_rebuild_uses_a_new_image_and_waits_for_its_component_release(tmp_path, monkeypatch):
    store = Store(tmp_path)
    task = store.create('test', 'test', 'orders', execution_mode='single')
    task_id = task['id']
    old_image = f'software-factory/orders:{task_id}'
    files = [{'path':'app.py','content':'print("updated")'}]
    digest = source_digest(files)
    validation = dict(runtime='kata-clh', ok=True, sandbox_id='test', root_status=200,
                      health_status=200, sha256=digest)
    store.update(task_id, files=files, validation=validation, image=old_image,
                 built_source_sha256='0'*64, deployments=[
                     dict(environment='development', release='old', tests_passed=True)])
    built = []
    binding = []
    def command(args, **kw):
        if args[:2] == ['docker','build']:
            built.append(args[args.index('-t') + 1])
        return b''
    def apply(docs):
        raise AssertionError('Do not replace an existing component, workload or binding on an image revision')
    release_sequence = iter(['old', 'new'])
    def get(kind, name):
        if kind == 'projectreleasebinding':
            return {'status':{'namespace':'dev'}}
        if kind == 'component':
            return {'status':{'latestRelease':{'name':next(release_sequence)}}}
        if kind == 'componentrelease':
            image = old_image if name == 'old' else built[0]
            return {'spec':{'workload':{'container':{'image':image}}}}
        assert kind == 'releasebinding'
        return {'metadata':{}, 'status':{'conditions':[{'type':'Ready','status':'True'}]}}
    observations = []
    def list_pods(*args):
        import json
        if args[0] == 'patch':
            patch = json.loads(args[args.index('-p')+1])
            if args[1] == 'workload':
                assert patch == {'spec':{'container':{'image':built[0]}}}
            else:
                assert args[1] == 'releasebinding'
                binding.append(patch['spec']['releaseName'])
            return b'patched'

        image = old_image if not observations else built[0]
        observations.append(image)
        return json.dumps({'items':[{'metadata':{'name':'app'},'spec':{'containers':[{'image':image}]},
                                     'status':{'phase':'Running','conditions':[{'type':'Ready','status':'True'}]}}]})
    monkeypatch.setattr(cluster, 'kube', list_pods)
    monkeypatch.setattr(cluster, 'command', command)
    monkeypatch.setattr(cluster, 'get', get)
    monkeypatch.setattr(cluster, 'apply', apply)
    monkeypatch.setattr(cluster, 'ensure_project', lambda: None)
    monkeypatch.setattr(cluster.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(cluster, 'health', lambda *args: 'ok')
    monkeypatch.setattr(cluster, 'proxy_service', lambda *args: (200, {'Content-Type':'text/html'}, b'ok'))
    Pipeline(store).build_and_deploy(task_id, 'development')
    task = store.get(task_id)
    assert built == [f'{old_image}-{digest[:16]}']
    assert binding == ['new']
    assert observations == [old_image, built[0]]
    assert task['image'] == task['deployments'][0]['image'] == built[0]
    assert task['deployments'][0]['release'] == 'new'
