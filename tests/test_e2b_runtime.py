from pathlib import PurePosixPath
import subprocess
import sys
from types import SimpleNamespace

import pytest

from factory import e2b_runtime


@pytest.mark.parametrize(('address', 'expected'), [
    ('http://127.0.0.1:13001/', 'http://127.0.0.1:13001'),
    ('https://dashboard.example', 'https://dashboard.example'),
    ('https://key@dashboard.example', None),
    ('http://dashboard.example', None),
])
def test_dashboard_address_is_a_public_root_url(monkeypatch, address, expected):
    monkeypatch.setenv('E2B_DASHBOARD_URL', address)
    assert e2b_runtime.dashboard_url() == expected


CONTRACT = {'requirements': ['Show a greeting'], 'endpoints': [], 'ui': ['Show a title']}
HTML = '<!doctype html><html><body><h1>Greeting</h1></body></html>'
APP = '''
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/health':
            ok = 'DATABASE_URL' not in os.environ and 'E2B_API_KEY' not in os.environ
            self.send_response(200 if ok else 404)
            self.end_headers()
        elif self.path == '/':
            index = Path('index.html')
            body = index.read_bytes() if index.is_file() else b'<html>Greeting</html>'
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)


with HTTPServer(('127.0.0.1', 0), Handler) as server:
    Path('test-port').write_text(str(server.server_port))
    server.serve_forever()
'''

# Emulate the sandbox's port 8080 with an ephemeral local test port, leaving
# the host's services alone. Keep the real HTTP request and response handling.
_TEST_LOOPBACK = '''
import http.client
from pathlib import Path

original_connection = http.client.HTTPConnection


def loopback_connection(host, port, **options):
    assert (host, port) == ('127.0.0.1', 8080)
    return original_connection(host, int(Path('test-port').read_text()), **options)


http.client.HTTPConnection = loopback_connection
'''


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.delenv('E2B_API_KEY', raising=False)
    monkeypatch.delenv('FACTORY_E2B_API_KEY', raising=False)
    monkeypatch.delenv('FACTORY_E2B_EMBED_API_KEY', raising=False)
    monkeypatch.delenv('E2B_API_URL', raising=False)
    monkeypatch.delenv('E2B_SANDBOX_URL', raising=False)
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setitem(sys.modules, 'e2b', SimpleNamespace(Sandbox=object()))
    return tmp_path / 'config' / 'software-factory' / 'e2b-key'


def test_configured_reads_only_private_key_files_on_demand(config):
    assert e2b_runtime.RUNTIME == 'e2b'
    assert e2b_runtime.configured() is False
    config.parent.mkdir(parents=True)
    config.write_text('test-file-key\n')
    config.chmod(0o640)
    assert e2b_runtime.configured() is False
    config.chmod(0o600)
    assert e2b_runtime.configured() is True
    private_file = config.with_suffix('.private')
    config.rename(private_file)
    config.symlink_to(private_file)
    assert e2b_runtime.configured() is False


@pytest.mark.parametrize('variable', ['E2B_API_KEY', 'FACTORY_E2B_API_KEY'])
def test_configured_accepts_either_env_key_and_requires_sdk(config, monkeypatch, variable):
    monkeypatch.setenv(variable, ' test-env-key ')
    assert e2b_runtime.configured() is True
    monkeypatch.setitem(sys.modules, 'e2b', None)
    assert e2b_runtime.configured() is False


def test_configured_uses_default_config_home(config, monkeypatch, tmp_path):
    monkeypatch.delenv('XDG_CONFIG_HOME')
    key_file = tmp_path / '.config' / 'software-factory' / 'e2b-key'
    key_file.parent.mkdir(parents=True)
    key_file.touch(mode=0o600)
    key_file.write_text('test-default-key')
    assert e2b_runtime.configured() is True


def test_unsupported_sandbox_endpoint_is_unconfigured_and_never_contacted(cloud, monkeypatch):
    monkeypatch.setenv('E2B_SANDBOX_URL', 'http://localhost:3002')
    assert e2b_runtime.configured() is False
    with pytest.raises(RuntimeError, match='E2B') as error:
        with e2b_runtime.role_session('server'):
            pytest.fail('Role started with an unsupported sandbox endpoint')
    assert error.value.code == 'unsupported_endpoint'
    assert cloud == []


def test_embed_validates_artifacts_via_the_local_instance(cloud, config, monkeypatch):
    monkeypatch.setenv('E2B_API_URL', 'http://127.0.0.1:3000')
    monkeypatch.setenv('E2B_SANDBOX_URL', 'http://127.0.0.1:3002')
    config.parent.mkdir(parents=True)
    embed_key = config.with_name('e2b-embed-key')
    embed_key.touch(mode=0o600)
    embed_key.write_text('test-embed-key\n')

    assert e2b_runtime.configured() is True
    assert e2b_runtime.validate({'app.py': APP})['health_status'] == 200
    options, sandbox = cloud[0]
    assert options['template'] == 'base'
    assert options['api_url'] == 'http://127.0.0.1:3000'
    assert options['sandbox_url'] == 'http://127.0.0.1:3002'
    assert options['api_key'] == 'test-embed-key'
    assert options['allow_internet_access'] is False
    assert options['network']['allow_public_traffic'] is False
    assert sandbox.killed


def test_embed_does_not_send_cloud_key_to_custom_addresses(cloud, monkeypatch):
    monkeypatch.setenv('E2B_API_URL', 'https://api.embed.example')
    monkeypatch.setenv('E2B_SANDBOX_URL', 'https://sandboxes.embed.example')

    assert e2b_runtime.configured() is False
    with pytest.raises(e2b_runtime.E2BError) as error:
        e2b_runtime.validate({'app.py': APP})
    assert error.value.code == 'missing_key'
    assert cloud == []


@pytest.mark.parametrize('url', ['', 'http://embed.example:3000', 'https://ignored@embed.example'])
def test_embed_incomplete_or_unsafe_configuration_does_not_fall_back_to_cloud(cloud, monkeypatch, url):
    monkeypatch.setenv('E2B_API_URL', url)
    monkeypatch.setenv('E2B_SANDBOX_URL', 'http://localhost:3002')
    monkeypatch.setenv('FACTORY_E2B_EMBED_API_KEY', 'test-embed-key')

    assert e2b_runtime.configured() is False
    with pytest.raises(e2b_runtime.E2BError) as error:
        e2b_runtime.validate({'app.py': APP})
    assert error.value.code == 'unsupported_endpoint'
    assert cloud == []


class LocalSandbox:
    """Replace cloud I/O and run the trusted scripts with controlled fixtures."""

    def __init__(self, directory, number):
        self.directory = directory
        self.sandbox_id = f'test-sandbox-{number}'
        self.uploads = {}
        self.files = SimpleNamespace(write=self.write)
        self.commands = SimpleNamespace(run=self.run)
        self.killed = False

    def write(self, path, data, *, request_timeout):
        assert request_timeout > 0
        destination = self.directory.joinpath(*PurePosixPath(path).parts[1:])
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        self.uploads[destination.name] = data

    def run(self, cmd, *, cwd, shell, timeout, retain_output, on_stdout):
        assert shell[0] == 'python3'
        assert retain_output is False
        directory = self.directory.joinpath(*PurePosixPath(cwd).parts[1:])
        result = subprocess.run(
            [sys.executable, *shell[1:], _TEST_LOOPBACK + '\n' + cmd], cwd=directory,
            env={'E2B_API_KEY': 'test-sentinel', 'DATABASE_URL': 'test-sentinel'},
            timeout=timeout, capture_output=True, text=True,
        )
        on_stdout(result.stdout)
        if result.returncode:
            raise RuntimeError(result.stderr)
        return SimpleNamespace(exit_code=0, stdout=None, stderr=None, error=None)

    def kill(self, *, request_timeout):
        assert request_timeout > 0
        self.killed = True
        return True


@pytest.fixture
def cloud(config, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setenv('E2B_API_KEY', 'test-host-api-key')
    monkeypatch.setenv('FACTORY_E2B_API_KEY', 'unused-factory-key')

    def create(**kwargs):
        sandbox = LocalSandbox(tmp_path / f'sandbox-{len(calls)}', len(calls))
        calls.append((kwargs, sandbox))
        return sandbox

    monkeypatch.setitem(sys.modules, 'e2b', SimpleNamespace(Sandbox=SimpleNamespace(create=create)))
    return calls


def test_server_role_compiles_uploaded_source_without_executing_it(cloud, monkeypatch):
    monkeypatch.setenv('E2B_DEBUG', 'true')
    source = 'raise AssertionError("must never execute during the role check")\n'
    with e2b_runtime.role_session('server') as worker:
        options, sandbox = cloud[0]
        assert worker.sandbox_id == 'test-sandbox-0'
        assert options['timeout'] == 900
        assert options['allow_internet_access'] is False
        assert options['secure'] is True
        assert options['network']['allow_public_traffic'] is False
        assert options['debug'] is False
        assert options['api_key'] == 'test-host-api-key'
        assert not options.get('envs')
        worker.check(source)
        assert sandbox.uploads['app.py'] == source.encode()
        assert all(b'test-host-api-key' not in data for data in sandbox.uploads.values())
        assert not sandbox.killed
    assert sandbox.killed


def test_role_failure_kills_sandbox_and_sanitizes_source_error(cloud):
    with pytest.raises(RuntimeError, match='E2B') as error:
        with e2b_runtime.role_session('server') as worker:
            worker.check('invalid secret-in-source = !')
    assert 'secret-in-source' not in str(error.value)
    assert error.value.__context__ is None
    assert cloud[0][1].killed


def test_each_role_gets_a_fresh_sandbox_with_its_own_artifacts(cloud):
    source = 'raise AssertionError("compile only")'
    verdict = {'approved': False, 'errors': [{'artifact': 'both', 'message': 'Make them agree'}]}
    inputs = [('analyst', CONTRACT), ('server', source), ('ui', HTML), ('reviewer', verdict)]
    for number, (role, result) in enumerate(inputs):
        with e2b_runtime.role_session(role) as worker:
            assert worker.sandbox_id == f'test-sandbox-{number}'
            if role == 'reviewer':
                worker.check(result, files={'app.py': source, 'index.html': HTML})
            else:
                worker.check(result)
    assert [set(sandbox.uploads) for _, sandbox in cloud] == [
        {'result.json'}, {'app.py'}, {'index.html'}, {'result.json', 'app.py', 'index.html'},
    ]
    assert all(sandbox.killed for _, sandbox in cloud)


@pytest.mark.parametrize(('role', 'result'), [
    ('analyst', {'requirements': 'not a list', 'endpoints': [], 'ui': []}),
    ('ui', '<h1>fragment</h1>'),
    ('reviewer', {'approved': True, 'errors': [{'artifact': 'both', 'message': 'Issue'}]}),
])
def test_role_checker_rejects_malformed_artifacts(cloud, role, result):
    with e2b_runtime.role_session(role) as worker, pytest.raises(RuntimeError, match='E2B'):
        worker.check(result)
    assert cloud[0][1].killed


def test_reviewer_verdict_can_be_checked_without_merged_files(cloud):
    with e2b_runtime.role_session('reviewer') as worker:
        worker.check({'approved': True, 'errors': []})
    assert set(cloud[0][1].uploads) == {'result.json'}


def test_final_http_probe_uses_fresh_sandbox_and_only_app_artifacts(cloud, monkeypatch):
    monkeypatch.setenv('DATABASE_URL', 'unavailable-in-sandbox')
    with e2b_runtime.role_session('server') as worker:
        worker.check(APP)

    evidence = e2b_runtime.validate([
        {'path': 'app.py', 'content': APP},
        {'path': 'index.html', 'content': HTML},
        {'path': 'Dockerfile', 'content': 'This file must never be uploaded or run'},
    ])

    assert evidence == {'ok': True, 'runtime': 'e2b', 'health_status': 200,
                        'sandbox_id': 'test-sandbox-1'}
    assert cloud[1][0]['timeout'] == 300
    assert set(cloud[1][1].uploads) == {'app.py', 'index.html'}
    assert all(sandbox.killed for _, sandbox in cloud)


def test_final_probe_accepts_html_root_served_by_app_py_only(cloud):
    assert e2b_runtime.validate({'app.py': APP})['health_status'] == 200


@pytest.mark.parametrize('with_frontend', [False, True], ids=['app-only', 'with-frontend'])
@pytest.mark.parametrize(('original', 'replacement'), [
    ('self.send_response(200)', 'self.send_response(404)'),
    ('text/html; charset=utf-8', 'application/json'),
    ('self.wfile.write(body)', 'pass'),
], ids=['non-200', 'wrong-content-type', 'empty-body'])
def test_final_probe_rejects_an_invalid_homepage(cloud, with_frontend, original, replacement):
    files = {'app.py': APP.replace(original, replacement)}
    if with_frontend:
        files['index.html'] = HTML
    with pytest.raises(RuntimeError, match='E2B') as error:
        e2b_runtime.validate(files)
    assert error.value.code == 'root_failed'
    assert cloud[0][1].killed


def test_final_probe_fails_closed_when_app_exits_before_health(cloud, caplog, capsys):
    with pytest.raises(RuntimeError, match='E2B') as error:
        e2b_runtime.validate({'app.py': 'raise RuntimeError("app-private-output")'})
    assert error.value.code == 'health_failed'
    assert 'app-private-output' not in str(error.value) + caplog.text + capsys.readouterr().err
    assert cloud[0][1].killed


@pytest.mark.parametrize('files', [
    {'../app.py': APP}, {'index.html': HTML}, {'app.py': 'я' * 30_001},
    [{'path': 'app.py', 'content': APP}, {'path': 'app.py', 'content': APP}],
])
def test_final_probe_rejects_invalid_files_before_starting_a_sandbox(cloud, files):
    with pytest.raises(RuntimeError, match='E2B') as error:
        e2b_runtime.validate(files)
    assert error.value.code == 'invalid_payload'
    assert cloud == []


def test_public_start_failure_discards_private_sdk_error(config, monkeypatch, caplog, capsys):
    monkeypatch.setenv('FACTORY_E2B_API_KEY', 'test-secret-api-key')

    def create(**options):
        raise RuntimeError(f"Private provider diagnostic {options['api_key']}")

    monkeypatch.setitem(sys.modules, 'e2b', SimpleNamespace(Sandbox=SimpleNamespace(create=create)))
    with pytest.raises(RuntimeError, match='E2B') as error:
        with e2b_runtime.role_session('server'):
            pytest.fail('Caller ran after failed sandbox creation')

    assert error.value.code == 'start_failed'
    assert error.value.__context__ is None
    assert 'test-secret-api-key' not in str(error.value) + caplog.text + capsys.readouterr().err


@pytest.mark.parametrize('chunks', [(), ('ROLE_OK\n', 'x' * 100_000)])
def test_role_rejects_oversized_or_missing_evidence(cloud, monkeypatch, chunks):
    def run(*args, on_stdout, retain_output, **kwargs):
        assert retain_output is False
        for chunk in chunks:
            on_stdout(chunk)
        return SimpleNamespace(exit_code=0, stdout=None, stderr=None, error=None)

    with e2b_runtime.role_session('server') as worker:
        monkeypatch.setattr(cloud[0][1].commands, 'run', run)
        with pytest.raises(RuntimeError, match='E2B') as error:
            worker.check('pass\n')
    assert error.value.code == 'role_failed'
    assert cloud[0][1].killed


def test_closed_role_session_cannot_send_another_check(cloud):
    with e2b_runtime.role_session('server') as worker:
        pass
    with pytest.raises(RuntimeError, match='E2B'):
        worker.check('pass\n')
    assert cloud[0][1].uploads == {}


def test_transient_start_failure_is_retried(config, monkeypatch):
    monkeypatch.setenv('FACTORY_E2B_API_KEY', 'test-secret-api-key')
    monkeypatch.setattr(e2b_runtime, '_START_RETRY_DELAY', 0)
    attempts = []

    class Sandbox:
        sandbox_id = 'sbx-retry'

        def kill(self, **options):
            pass

    def create(**options):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError('control plane busy')
        return Sandbox()

    monkeypatch.setitem(sys.modules, 'e2b', SimpleNamespace(Sandbox=SimpleNamespace(create=create)))
    with e2b_runtime.role_session('server') as worker:
        assert worker.sandbox_id == 'sbx-retry'
    assert len(attempts) == 2
