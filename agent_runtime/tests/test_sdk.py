"""Real SDK loop against a deterministic HTTP provider, no SDK mocks."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import pytest
from .test_adapter import bundle


def test_real_sdk_retries_invalid_bundle_without_host_tools(monkeypatch):
    from agent_runtime.worker import run_generation
    from agent_runtime.adapter import Config
    requests = []
    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append(body)
            files = bundle()
            if len(requests) == 1: files[0]['path'] = '../outside.py'
            response = {'id':'test', 'object':'chat.completion', 'created':1, 'model':'qwen3:0.6b',
                'choices':[{'index':0, 'finish_reason':'tool_calls', 'message':{
                    'role':'assistant', 'content':None, 'tool_calls':[{'id':f'call_{len(requests)}',
                    'type':'function', 'function':{'name':'submit_bundle', 'arguments':json.dumps({'files':files})}}]}}],
                'usage':{'prompt_tokens':100,'completion_tokens':100,'total_tokens':200}}
            data = json.dumps(response).encode()
            self.send_response(200); self.send_header('Content-Type','application/json'); self.end_headers(); self.wfile.write(data)
    server = ThreadingHTTPServer(('127.0.0.1',0),Provider)
    thread = threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    try:
        result = run_generation('Build a healthy HTTP service', Config('openai/qwen3:0.6b',f'http://127.0.0.1:{server.server_port}/v1',30,3, mode='tools'))
    finally:
        server.shutdown(); server.server_close(); thread.join()
    assert result == bundle()
    assert len(requests) == 2
    assert {t['function']['name'] for t in requests[0]['tools']} == {'submit_bundle'}
    assert any(m['role'] == 'tool' and 'Only unique' in str(m['content']) for m in requests[1]['messages'])


def test_real_sdk_structured_output_without_tools():
    from agent_runtime.worker import run_generation
    from agent_runtime.adapter import Config
    requests = []
    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append(body)
            files = bundle()
            if len(requests) == 1: files[0]['content'] = '!invalid python'
            response = {'id':'test', 'object':'chat.completion', 'created':1, 'model':'qwen3:1.7b',
                'choices':[{'index':0, 'finish_reason':'stop', 'message':{
                    'role':'assistant', 'content':json.dumps({'files':{file['path']:file['content'] for file in files if file['path'] != 'Dockerfile'}})}}],
                'usage':{'prompt_tokens':100,'completion_tokens':100,'total_tokens':200}}
            self.send_response(200); self.send_header('Content-Type','application/json'); self.end_headers()
            self.wfile.write(json.dumps(response).encode())
    server = ThreadingHTTPServer(('127.0.0.1',0),Provider)
    thread = threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    try:
        result = run_generation('Build a healthy HTTP service', Config('openai/qwen3:1.7b',f'http://127.0.0.1:{server.server_port}/v1',30,3))
    finally:
        server.shutdown(); server.server_close(); thread.join()
    assert result == bundle()
    assert len(requests) == 2
    assert not requests[0].get('tools')
    assert requests[0]['format']['properties']['files']['type'] == 'object'
    assert any('invalid Python' in str(m['content']) for m in requests[1]['messages'])


def test_generation_wallclock_limit_kills_sdk_worker(monkeypatch, tmp_path):
    import time
    from agent_runtime import generate
    class SlowProvider(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            time.sleep(15)
    server = ThreadingHTTPServer(('127.0.0.1',0), SlowProvider)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    monkeypatch.setenv('FACTORY_LLM_BACKEND','ollama')
    monkeypatch.setenv('FACTORY_LLM_BASE_URL',f'http://127.0.0.1:{server.server_port}/v1')
    monkeypatch.setenv('FACTORY_LLM_MODEL','qwen3:1.7b')
    monkeypatch.setenv('FACTORY_AGENT_TIMEOUT','10')
    before = time.monotonic()
    try:
        with pytest.raises(RuntimeError, match='wall-clock'):
            generate('Build a greeting service',tmp_path/'output',lambda message: None)
    finally:
        server.shutdown(); server.server_close(); thread.join()
    assert time.monotonic()-before < 14
    assert not (tmp_path/'output').exists()
def test_openai_provider_requires_its_own_login(monkeypatch):
    import pytest
    from openhands.sdk.llm.auth.openai import OpenAISubscriptionAuth
    from agent_runtime.adapter import Config
    from agent_runtime.worker import SubscriptionLoginRequired, _structured_llm

    monkeypatch.setattr(OpenAISubscriptionAuth, 'refresh_if_needed_sync', lambda self: None)
    config = Config('openai/gpt-6-sol', None, 30, 1, provider='openai')
    with pytest.raises(SubscriptionLoginRequired):
        _structured_llm(config)
