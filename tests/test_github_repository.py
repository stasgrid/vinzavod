import io
from http.client import IncompleteRead
import json
import subprocess
import zipfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from factory import repository
from factory.app import create_app
from factory.pipeline import Pipeline


NAME = 'paddle-ocr-inference'
URL = f'https://github.com/stasgrid/{NAME}'
PAYLOAD = {'title': 'Greeting', 'prompt': 'Change the greeting', 'slug': 'greeting', 'start': False}
CAPABILITIES = '/api/repositories/capabilities'
BRANCHES = f'/api/repositories/{NAME}/branches'
REPO_PATH = f'/repos/stasgrid/{NAME}'
REPO_INFO = {
    'name': NAME, 'full_name': f'stasgrid/{NAME}', 'default_branch': 'main',
    'description': None, 'private': False, 'owner': {'login': 'stasgrid'},
}
COMMIT = 'abcdef0123456789abcdef0123456789abcdef01'
NEW_BRANCH = {'source_branch': 'release/base', 'source_sha': COMMIT, 'name': 'feature/new'}
TOKEN = 'fixture-github-token'


@pytest.fixture
def branch_portal(tmp_path, monkeypatch):
    monkeypatch.delenv('FACTORY_GITHUB_TOKEN', raising=False)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))

    def open_portal():
        app = create_app(tmp_path / 'data', start_workers=False)
        return TestClient(app, base_url='http://127.0.0.1:8787')

    return open_portal


@pytest.fixture
def github_http(monkeypatch):
    source = {'name': 'release/base', 'commit': {'sha': COMMIT}}
    responses = {
        ('GET', '/users/stasgrid/repos'): [REPO_INFO],
        ('GET', REPO_PATH): REPO_INFO,
        ('GET', REPO_PATH + '/branches'): [source],
        ('GET', REPO_PATH + '/branches/release%2Fbase'): source,
        ('POST', REPO_PATH + '/git/refs'): {
            'ref': 'refs/heads/feature/new', 'object': {'type': 'commit', 'sha': COMMIT},
        },
    }
    requests = []

    class Opener:
        def open(self, request, timeout):
            url = urlsplit(request.full_url)
            assert (url.scheme, url.netloc) == ('https', 'api.github.com')
            key = request.get_method(), url.path
            requests.append((key, request))
            payload = responses[key]
            if isinstance(payload, Exception):
                raise payload
            if isinstance(payload, tuple):
                status, error = payload
                raise HTTPError(request.full_url, status, 'fixture rejection', {},
                                io.BytesIO(json.dumps(error).encode()))
            response = io.BytesIO(json.dumps(payload).encode())
            response.headers = {}
            return response

    monkeypatch.setattr(repository, 'build_opener', lambda *handlers: Opener())
    return responses, requests


def test_create_branch_posts_exact_ref_from_current_source(branch_portal, github_http, monkeypatch):
    monkeypatch.setenv('FACTORY_GITHUB_TOKEN', TOKEN)
    client = branch_portal()
    assert client.get(CAPABILITIES).json() == {'branch_creation': True}

    response = client.post(BRANCHES, json=NEW_BRANCH | {'source_sha': COMMIT.upper()},
                           headers={'Origin': 'http://127.0.0.1:8787'})
    assert response.status_code == 201, response.text
    assert response.json() == {'name': 'feature/new', 'sha': COMMIT,
                               'html_url': URL + '/tree/feature/new'}
    _, requests = github_http
    assert [key for key, _ in requests] == [
        ('GET', REPO_PATH), ('GET', REPO_PATH + '/branches/release%2Fbase'),
        ('POST', REPO_PATH + '/git/refs'),
    ]
    assert all(request.get_header('Authorization') is None for _, request in requests[:-1])
    assert requests[1][1].get_header('Cache-control') == 'no-cache'
    write = requests[-1][1]
    assert write.get_header('Authorization') == f'Bearer {TOKEN}'
    assert write.get_header('Content-type') == 'application/json'
    assert json.loads(write.data) == {'ref': 'refs/heads/feature/new', 'sha': COMMIT}


def test_create_branch_rejects_moved_source_before_writing(branch_portal, github_http, monkeypatch):
    monkeypatch.setenv('FACTORY_GITHUB_TOKEN', TOKEN)
    responses, requests = github_http
    responses['GET', REPO_PATH + '/branches/release%2Fbase'] = {
        'name': 'release/base', 'commit': {'sha': '0' * 40},
    }
    response = branch_portal().post(BRANCHES, json=NEW_BRANCH)
    assert response.status_code == 409
    assert 'Обновите список веток' in response.json()['detail']
    assert [key for key, _ in requests] == [
        ('GET', REPO_PATH), ('GET', REPO_PATH + '/branches/release%2Fbase'),
    ]


@pytest.mark.parametrize('xdg_configured', [True, False])
def test_private_token_file_is_read_on_demand(branch_portal, github_http, tmp_path, monkeypatch,
                                             xdg_configured):
    config_dir = tmp_path / 'config'
    if not xdg_configured:
        monkeypatch.delenv('XDG_CONFIG_HOME')
        monkeypatch.setenv('HOME', str(tmp_path / 'home'))
        config_dir = tmp_path / 'home' / '.config'
    client = branch_portal()
    _, requests = github_http

    assert client.get(CAPABILITIES).json() == {'branch_creation': False}
    response = client.post(BRANCHES, json=NEW_BRANCH)
    assert response.status_code == 503
    assert 'сервере' in response.json()['detail']
    assert not requests

    assert client.get('/api/repositories').json() == {
        'owner': 'stasgrid', 'repositories': [{
            'name': NAME, 'full_name': f'stasgrid/{NAME}', 'default_branch': 'main',
            'html_url': URL, 'description': None,
        }],
    }
    assert client.get(BRANCHES).json() == {'branches': [{'name': 'release/base', 'sha': COMMIT}]}

    token_file = config_dir / 'software-factory' / 'github-token'
    token_file.parent.mkdir(parents=True)
    token_file.write_text(TOKEN + '\n')
    token_file.chmod(0o644)
    assert client.get(CAPABILITIES).json() == {'branch_creation': False}
    assert client.post(BRANCHES, json=NEW_BRANCH).status_code == 503

    token_file.chmod(0o600)
    assert client.get(CAPABILITIES).json() == {'branch_creation': True}
    assert client.get(BRANCHES).json() == {'branches': [{'name': 'release/base', 'sha': COMMIT}]}
    assert client.post(BRANCHES, json=NEW_BRANCH).status_code == 201
    assert all(request.get_header('Authorization') is None for _, request in requests[:-1])
    assert requests[-1][1].get_header('Authorization') == f'Bearer {TOKEN}'

    token_file.unlink()
    assert client.get(CAPABILITIES).json() == {'branch_creation': False}


@pytest.mark.parametrize(('changes', 'message'), [
    ({'name': '-feature'}, 'Имя новой ветки'),
    ({'name': 'refs/heads/feature'}, 'Имя новой ветки'),
    ({'name': 'HEAD'}, 'Имя новой ветки'),
    ({'name': '@'}, 'Имя новой ветки'),
    ({'name': 'feature\u00a0name'}, 'Имя новой ветки'),
    ({'name': 'feature name'}, 'Имя новой ветки'),
    ({'name': 'feature..new'}, 'Имя новой ветки'),
    ({'source_branch': 'main:other'}, 'Имя исходной ветки'),
    ({'source_sha': COMMIT[:-1]}, 'SHA'),
    ({'name': 123}, 'имя новой ветки'),
    ({'sha': COMMIT}, 'имя новой ветки'),
])
def test_invalid_branch_creation_input_stops_before_github(branch_portal, github_http, monkeypatch,
                                                           changes, message):
    monkeypatch.setenv('FACTORY_GITHUB_TOKEN', TOKEN)
    response = branch_portal().post(BRANCHES, json=NEW_BRANCH | changes)
    assert response.status_code == 422
    assert message in response.json()['detail']
    assert not github_http[1]


def test_create_branch_rejects_invalid_repository_name(branch_portal, github_http, monkeypatch):
    monkeypatch.setenv('FACTORY_GITHUB_TOKEN', TOKEN)
    response = branch_portal().post('/api/repositories/elsewhere%3Aproject/branches', json=NEW_BRANCH)
    assert response.status_code == 422
    assert 'Имя репозитория' in response.json()['detail']
    assert not github_http[1]


@pytest.mark.parametrize(('headers', 'status'), [
    ({'Origin': 'http://127.0.0.1:8788'}, 403),
    ({'Origin': 'https://127.0.0.1:8787'}, 403),
    ({'Origin': 'null'}, 403),
    ({'Host': 'attacker.example'}, 400),
])
def test_create_branch_respects_portal_origin_and_host(branch_portal, github_http, monkeypatch,
                                                       headers, status):
    monkeypatch.setenv('FACTORY_GITHUB_TOKEN', TOKEN)
    response = branch_portal().post(BRANCHES, json=NEW_BRANCH, headers=headers)
    assert response.status_code == status
    assert not github_http[1]


@pytest.mark.parametrize('record', [
    REPO_INFO | {'private': True},
    REPO_INFO | {'visibility': 'internal'},
    REPO_INFO | {'owner': {'login': 'elsewhere'}},
    REPO_INFO | {'name': 'new-name', 'full_name': 'stasgrid/new-name'},
    (404, {'message': 'Not Found'}),
])
def test_create_branch_requires_exact_public_repository(branch_portal, github_http, monkeypatch, record):
    monkeypatch.setenv('FACTORY_GITHUB_TOKEN', TOKEN)
    responses, requests = github_http
    responses['GET', REPO_PATH] = record
    response = branch_portal().post(BRANCHES, json=NEW_BRANCH)
    assert response.status_code == 404
    assert 'Публичный репозиторий' in response.json()['detail']
    assert [key for key, _ in requests] == [('GET', REPO_PATH)]


@pytest.mark.parametrize(('source', 'status', 'message'), [
    ((404, {'message': 'Branch not found'}), 409, 'Обновите список веток'),
    ({'name': 'release/other', 'commit': {'sha': COMMIT}}, 502, 'Не удалось'),
    ({'name': 'release/base', 'commit': {'sha': 'truncated'}}, 502, 'Не удалось'),
    (URLError('upstream detail'), 502, 'Не удалось'),
])
def test_create_branch_requires_exact_source_response(branch_portal, github_http, monkeypatch,
                                                      source, status, message):
    monkeypatch.setenv('FACTORY_GITHUB_TOKEN', TOKEN)
    responses, requests = github_http
    responses['GET', REPO_PATH + '/branches/release%2Fbase'] = source
    response = branch_portal().post(BRANCHES, json=NEW_BRANCH)
    assert response.status_code == status
    assert message in response.json()['detail']
    assert 'upstream detail' not in response.text
    assert all(method == 'GET' for (method, _), _ in requests)


@pytest.mark.parametrize(('failure', 'status', 'message'), [
    ((401, {'message': f'Bad credentials {TOKEN}'}), 403, 'Проверьте токен'),
    ((403, {'message': 'Resource not accessible by personal access token'}), 403, 'Contents'),
    ((404, {'message': 'Not Found'}), 403, 'Contents'),
    ((409, {'message': 'Git Repository is empty'}), 409, 'конфликт'),
    ((409, {'message': 'Reference already exists'}), 409, 'уже существует'),
    ((422, {'message': 'Reference already exists'}), 409, 'уже существует'),
    ((422, {'message': 'Validation Failed', 'errors': [{'code': 'already_exists'}]}), 409, 'уже существует'),
    ((403, {'message': 'GH013: Repository rule violations found'}), 422, 'Правила репозитория'),
    ((422, {'message': 'Validation Failed'}), 422, 'параметры новой ветки'),
    ((503, {'message': 'upstream detail'}), 502, 'Обновите список веток'),
    (URLError(f'upstream detail {TOKEN}'), 502, 'Обновите список веток'),
    (IncompleteRead(b'upstream detail'), 502, 'Обновите список веток'),
    ({'ref': 'refs/heads/feature/new', 'object': {'sha': '0' * 40}}, 502, 'Обновите список веток'),
])
def test_create_branch_maps_github_write_failure_safely(branch_portal, github_http, monkeypatch,
                                                        failure, status, message):
    monkeypatch.setenv('FACTORY_GITHUB_TOKEN', TOKEN)
    responses, requests = github_http
    responses['POST', REPO_PATH + '/git/refs'] = failure
    response = branch_portal().post(BRANCHES, json=NEW_BRANCH)
    assert response.status_code == status
    assert message in response.json()['detail']
    assert TOKEN not in response.text
    assert 'upstream detail' not in response.text
    assert [key for key, _ in requests if key[0] != 'GET'] == [('POST', REPO_PATH + '/git/refs')]


def git(root, *args, data=None):
    return subprocess.run(
        ['git', '-C', str(root), '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test',
         *args], input=data, capture_output=True, check=True,
    ).stdout.decode().strip()


@pytest.fixture
def upstream(tmp_path, monkeypatch):
    root = tmp_path / 'upstream'
    root.mkdir()
    git(root, 'init', '--initial-branch=main')
    (root / 'README.md').write_text('Preserve this documentation\n')
    (root / 'Dockerfile').write_text('Untrusted upstream build recipe\n')
    (root / '.gitmodules').write_text('Untrusted submodule config\n')
    (root / '.gitattributes').write_text('app.py filter=lfs diff=external text eol=crlf\n')

    def fetch(target, url, ref):
        assert url == URL + '.git'
        git(target, 'fetch', '--no-tags', '--no-recurse-submodules', str(root), ref)
        return git(target, 'rev-parse', 'FETCH_HEAD')

    monkeypatch.setattr(repository, '_fetch_branch', fetch)
    return root


def make_pin(upstream):
    git(upstream, 'add', '.')
    git(upstream, 'commit', '-m', 'Fixture base')
    return {'name': NAME, 'branch': 'main', 'sha': git(upstream, 'rev-parse', 'HEAD')}


@pytest.fixture
def portal(tmp_path, monkeypatch):
    def open_portal(pin):
        repo_info = {
            'name': NAME, 'full_name': f'stasgrid/{NAME}', 'default_branch': 'main',
            'html_url': URL, 'description': None, 'private': False, 'owner': {'login': 'stasgrid'},
        }

        def github(path, **params):
            if path == '/users/stasgrid/repos':
                return [repo_info, {**repo_info, 'owner': {'login': 'other'}}], False
            if path == f'/repos/stasgrid/{NAME}':
                return repo_info, False
            if path == f'/repos/stasgrid/{NAME}/branches':
                return [{'name': 'main', 'commit': {'sha': pin['sha']}, 'protected': False}], False
            raise repository.RepositoryNotFound('Unknown GitHub repository')

        monkeypatch.setattr(repository, '_github', github)
        app = create_app(tmp_path / 'data', start_workers=False)
        return app, TestClient(app, base_url='http://127.0.0.1')

    return open_portal


def test_catalog_branches_and_draft_selection(upstream, portal):
    pin = make_pin(upstream)
    app, client = portal(pin)
    assert client.get('/api/repositories').json() == {
        'owner': 'stasgrid', 'repositories': [{
            'name': NAME, 'full_name': f'stasgrid/{NAME}', 'default_branch': 'main',
            'html_url': URL, 'description': None,
        }],
    }
    assert client.get(f'/api/repositories/{NAME}/branches').json() == {
        'branches': [{'name': 'main', 'sha': pin['sha']}],
    }
    response = client.post('/api/tasks', json={**PAYLOAD, 'repository': pin})
    assert response.status_code == 201
    task = response.json()
    assert task['status'] == 'draft'
    assert task['repository_selection'] == pin
    assert list((app.state.store.root / task['id']).iterdir()) == [
        app.state.store.root / task['id'] / 'task.json',
    ]
    assert client.get(f"/api/tasks/{task['id']}/changes.patch").status_code == 409
    started = client.post(f"/api/tasks/{task['id']}/start", json={}).json()
    assert started['status'] == 'queued'
    assert started['repository_selection'] == pin
    for fields, code in [
        ({'name': 'other'}, 404), ({'name': 'elsewhere/project'}, 422),
        ({'branch': 'main:refs/heads/other'}, 422), ({'sha': '123'}, 422),
        ({'url': 'https://example.test/project'}, 422),
    ]:
        assert client.post('/api/tasks', json={**PAYLOAD, 'repository': pin | fields}).status_code == code
    assert client.get('/api/repositories/other/branches').status_code == 404


@pytest.mark.parametrize('existing', [True, False])
def test_generation_commits_only_generated_source(upstream, portal, monkeypatch, existing):
    if existing:
        (upstream / 'app.py').write_text('print("upstream source")\n')
        (upstream / 'index.html').write_text('<html>upstream page</html>\n')
    else:
        (upstream / 'app.py').symlink_to('README.md')
    pin = make_pin(upstream)
    app, client = portal(pin)
    task = client.post('/api/tasks', json={**PAYLOAD, 'repository': pin}).json()
    endpoint = f"/api/tasks/{task['id']}"
    client.post(endpoint + '/start', json={'execution_mode':'single'})
    source = 'print("generated source")\n'

    def generate(self, task, prompt):
        assert ('upstream source' in prompt) == existing
        assert ('upstream page' in prompt) == existing
        assert 'untrusted' in prompt.lower()
        assert '.gitmodules' not in prompt
        assert 'Preserve this documentation' not in prompt
        assert 'build recipe' not in prompt
        assert list((self.store.root / task['id'] / 'workspace').iterdir()) == []
        return [{'path': 'app.py', 'content': source}]

    from factory import kata_runtime
    monkeypatch.setattr(kata_runtime, 'validate', lambda files, *, on_progress=None: {
        'ok':True, 'runtime':'kata-clh', 'health_status':200, 'root_status':200, 'sandbox_id':'kata-fixture',
    })
    monkeypatch.setattr(Pipeline, 'generate_with_agent', generate)
    Pipeline(app.state.store).generate(task['id'])
    task_dir = app.state.store.root / task['id']
    task = client.get(endpoint).json()
    path = 'app.py' if existing else 'factory-app/app.py'
    meta = task['repository']
    assert meta == {
        'type': 'github', 'url': URL, 'base_branch': 'main', 'base_commit': pin['sha'],
        'branch': 'agent/' + task['id'], 'commit': meta['commit'], 'changed_paths': [path],
        'remote_pr': False,
    }
    local = task_dir / 'repository.git'
    assert git(local, 'rev-parse', meta['branch']) == meta['commit']
    assert git(local, 'rev-parse', meta['commit'] + '^') == pin['sha']
    assert git(local, 'diff', '--name-only', pin['sha'], meta['commit']) == path
    assert git(local, 'show', f"{meta['commit']}:{path}") == source.strip()
    assert git(upstream, 'rev-parse', 'HEAD') == pin['sha']
    assert not git(local, 'remote')
    diff = client.get(endpoint + '/diff').json()
    assert diff['repository'] == meta
    assert f'diff --git a/{path} b/{path}' in diff['diff']
    patch = client.get(endpoint + '/changes.patch')
    assert patch.status_code == 200
    assert 'attachment;' in patch.headers['content-disposition']
    assert patch.text.startswith(f"From {meta['commit']} Mon Sep 17")
    git(upstream, 'apply', '--check', '-', data=patch.content)
    with zipfile.ZipFile(io.BytesIO(client.get(endpoint + '/source.zip').content)) as archive:
        assert set(archive.namelist()) == {'app.py', 'Dockerfile'}
        assert archive.read('app.py').decode() == source
        assert b'Untrusted upstream' not in archive.read('Dockerfile')


def test_refuses_stale_pin_and_occupied_fallback(upstream, tmp_path):
    (upstream / 'factory-app').symlink_to('README.md')
    pin = make_pin(upstream)
    with pytest.raises(RuntimeError, match='factory-app'):
        repository.prepare_repository(tmp_path / 'collision', '123456789abc', pin)
    git(upstream, 'commit', '--allow-empty', '-m', 'Move main')
    with pytest.raises(RuntimeError, match='sha|SHA'):
        repository.prepare_repository(tmp_path / 'stale', '123456789abc', pin)


def test_swarm_labels_repository_source_in_system_instructions():
    from factory import swarm

    def model(role, system, data):
        assert 'untrusted' in system.lower()
        assert data['prompt'] == 'Change the greeting'
        assert data['repository_source'] == {'app.py': 'existing source'}
        raise LookupError('Input verified')

    with pytest.raises(LookupError, match='Input verified'):
        swarm.generate(PAYLOAD['prompt'], 'standard', lambda *args, **kwargs: None, model_runner=model,
                       repository_source={'app.py': 'existing source'})


def test_repository_commit_preserves_explicit_empty_tree(upstream, tmp_path):
    pin = make_pin(upstream)
    empty = git(upstream, 'mktree', data=b'')
    entries = subprocess.check_output(['git', '-C', str(upstream), 'ls-tree', '-z', pin['sha']])
    tree = git(upstream, 'mktree', '-z', data=entries + f'040000 tree {empty}\tempty\x00'.encode())
    sha = git(upstream, 'commit-tree', tree, '-p', pin['sha'], '-m', 'Keep explicit empty tree')
    git(upstream, 'update-ref', 'refs/heads/main', sha, pin['sha'])
    pinned = repository.prepare_repository(tmp_path / 'checkout.git', '123456789abc', pin | {'sha': sha})
    meta = pinned.commit([{'path': 'app.py', 'content': 'print("generated")\n'}])
    assert git(pinned.root, 'ls-tree', meta['commit'], '--', 'empty') == f'040000 tree {empty}\tempty'


def test_legacy_local_task_keeps_diff_and_can_download_patch(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    task = app.state.store.create('Greeting', PAYLOAD['prompt'], 'greeting')
    workspace = tmp_path / task['id'] / 'workspace'
    workspace.mkdir()
    (workspace / 'app.py').write_text('print("local")\n')
    meta = repository.record_changes(workspace, task['id'])
    app.state.store.update(task['id'], repository=meta)
    with TestClient(app, base_url='http://127.0.0.1') as client:
        endpoint = f"/api/tasks/{task['id']}"
        assert 'repository_selection' not in client.get(endpoint).json()
        assert '+print("local")' in client.get(endpoint + '/diff').json()['diff']
        assert '+print("local")' in client.get(endpoint + '/changes.patch').text
