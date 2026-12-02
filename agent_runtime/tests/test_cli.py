import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).parents[2]


def test_cli_fails_closed_without_provider_config(tmp_path):
    prompt = tmp_path/'prompt'; prompt.write_text('Build a service')
    output = tmp_path/'output.json'
    env = {k:v for k,v in os.environ.items() if not k.startswith('FACTORY_')}
    result = subprocess.run([sys.executable,'-m','agent_runtime',str(prompt),str(tmp_path/'work'),str(output)],cwd=ROOT,env=env,capture_output=True,text=True,timeout=10)
    assert result.returncode == 1
    assert not output.exists()
    assert not (tmp_path/'work').exists()
    assert 'failed' in result.stderr


def test_cli_documents_exact_three_argument_contract():
    result = subprocess.run([sys.executable,'-m','agent_runtime'],cwd=ROOT,capture_output=True,text=True,timeout=10)
    assert result.returncode == 2
    assert 'PROMPT_FILE WORKSPACE OUTPUT_FILE' in result.stderr


def test_cli_failure_keeps_candidate_and_private_diagnostics_without_success_json(tmp_path):
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from .test_adapter import APP
    class Provider(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            response={'id':'cli-test','object':'chat.completion','created':1,'model':'qwen3:4b-instruct',
                'choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':json.dumps({'files':{'app.py':APP}})}}],
                'usage':{'prompt_tokens':100,'completion_tokens':100,'total_tokens':200}}
            self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers()
            self.wfile.write(json.dumps(response).encode())
    server=ThreadingHTTPServer(('127.0.0.1',0),Provider)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    bridge=tmp_path/'bridge.py'
    bridge.write_text('import json,sys\njson.load(sys.stdin)\nprint(json.dumps({"ok":False,"error":{"kind":"app_exit","stderr":"private-sensitive-trace"}}))\nsys.exit(1)\n')
    prompt=tmp_path/'prompt.txt';prompt.write_text('Build a health service')
    env=dict(os.environ,FACTORY_LLM_BACKEND='ollama',FACTORY_LLM_BASE_URL=f'http://127.0.0.1:{server.server_port}/v1',
             FACTORY_LLM_MODEL='qwen3:4b-instruct',FACTORY_AGENT_MODE='structured',FACTORY_AGENT_TIMEOUT='30',
             FACTORY_AGENT_MAX_REPAIRS='0',FACTORY_SANDBOX_MAX_RETRIES='0',
             FACTORY_SANDBOX_COMMAND=json.dumps([sys.executable,str(bridge)]))
    try:
        result=subprocess.run([sys.executable,'-m','agent_runtime',str(prompt),str(tmp_path/'work'),str(tmp_path/'result.json')],
                              cwd=ROOT,env=env,capture_output=True,text=True,timeout=40)
    finally:
        server.shutdown();server.server_close();thread.join()
    assert result.returncode == 1
    assert not (tmp_path/'result.json').exists()
    assert not (tmp_path/'work').exists()
    artifact=json.loads((tmp_path/'failed-candidate.json').read_text())
    assert artifact['files'][0]['content']==APP
    assert artifact['validation']=={'ok':False,'code':'app_exit','category':'app'}
    assert 'private-sensitive-trace' in json.dumps(artifact['attempts'])
    assert 'private-sensitive-trace' not in result.stderr
    assert 'app_exit; category=app' in result.stderr
    assert 'failed-candidate.json' in result.stderr
