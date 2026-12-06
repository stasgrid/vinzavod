"""Loopback-only development bridge to existing Kubernetes Ollama. No credentials.

Run: .venv-agent/bin/python -m agent_runtime.ollama_bridge
Only JSON chat/model routes are forwarded; streaming is deliberately disabled.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import subprocess
import os
import time
from pathlib import Path
from .protocol import BUNDLE_SCHEMA


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.forward()

    def do_POST(self):
        self.forward()

    def forward(self):
        if (self.command, self.path) not in {
            ('GET', '/v1/models'), ('GET', '/api/tags'),
            ('POST', '/v1/chat/completions'), ('POST', '/api/chat'),
        }:
            self.send_error(404); return
        length = int(self.headers.get('Content-Length', '0'))
        if not 0 <= length <= 256_000:
            self.send_error(413); return
        data = self.rfile.read(length)
        translate = self.path == '/v1/chat/completions'
        if self.command == 'POST':
            try:
                request = json.loads(data)
                request['stream'] = False
                request['think'] = False
                # Explicitly bound context size on CPU; Ollama defaults can be huge.
                options = request.setdefault('options', {})
                requested_tokens = options.get('num_predict')
                budget = (max(128, min(requested_tokens, 2500))
                          if not translate and type(requested_tokens) is int else 2500)
                requested_context = options.get('num_ctx')
                context = (max(2048, min(requested_context, 8192))
                           if not translate and type(requested_context) is int else 8192)
                options.update(num_ctx=context, num_predict=budget, temperature=0.1)
                if translate:
                    if not request.get('tools'):
                        request['format'] = BUNDLE_SCHEMA
                    for message in request.get('messages', []):
                        for call in message.get('tool_calls', []):
                            arguments = call['function'].get('arguments', {})
                            if isinstance(arguments, str): call['function']['arguments'] = json.loads(arguments)
                    request = {k:v for k,v in request.items() if k in {'model','messages','tools','stream','think','options','format'}}
                data = json.dumps(request).encode()
            except (ValueError, TypeError, AttributeError):
                self.send_error(400); return
        # A kubectl service proxy avoids requiring a host Ollama or published pod port.
        # A CPU-only 4B model can need several minutes for a full source file; stay above the factory timeout.
        prefix = ['docker', 'exec', '-i', 'k3d-openchoreo-server-0', 'wget', '-qO-', '-T', str(BRIDGE_TIMEOUT)]
        if self.command == 'POST':
            prefix += ['--header=Content-Type:application/json', '--post-file=/dev/stdin']
        url = ('http://10.43.71.185:11434' + ('/api/chat' if translate else self.path))
        try:
            started = time.monotonic()
            result = subprocess.run(prefix + [url], input=data, capture_output=True, timeout=BRIDGE_TIMEOUT + 10)
            if result.returncode and time.monotonic() - started >= BRIDGE_TIMEOUT - 1:
                self.send_error(504, 'Kubernetes Ollama timed out'); return
            if result.returncode or len(result.stdout) > 512_000:
                self.send_error(502, 'Kubernetes Ollama unavailable'); return
            if translate:
                native = json.loads(result.stdout)
                if os.environ.get('FACTORY_BRIDGE_DEBUG') == '1':
                    debug_path = Path(__file__).with_name('private-demo-response.json')
                    fd = os.open(debug_path, os.O_WRONLY|os.O_CREAT|os.O_TRUNC, 0o600)
                    with os.fdopen(fd, 'wb') as debug_file: debug_file.write(result.stdout)
                Path(__file__).with_name('provider-schema.json').write_text(json.dumps({'format':request.get('format'), 'tool_count':len(request.get('tools',[]))}))
                message = native['message']
                # Safe local diagnostics: no generated content, prompts, credentials or provider bodies.
                summary = {'model':native.get('model'), 'eval_count':native.get('eval_count'),
                           'content_chars':len(message.get('content','')), 'message_keys':list(message),
                           'thinking_chars':len(message.get('thinking','')), 'done_reason':native.get('done_reason'),
                           'tool_calls':[{'name':c.get('function',{}).get('name'),
                                          'argument_keys':list(c.get('function',{}).get('arguments',{}))}
                                         for c in message.get('tool_calls',[])]}
                Path(__file__).with_name('provider-status.json').write_text(json.dumps(summary))
                for i, call in enumerate(message.get('tool_calls', [])):
                    call.update(id=f'call_{i}', type='function')
                    call['function']['arguments'] = json.dumps(call['function']['arguments'])
                message.pop('thinking', None)
                payload = {'id':'ollama-local', 'object':'chat.completion', 'created':int(time.time()),
                           'model':native['model'], 'choices':[{'index':0, 'message':message,
                           'finish_reason':'tool_calls' if message.get('tool_calls') else 'stop'}],
                           'usage':{'prompt_tokens':native.get('prompt_eval_count',0),
                                    'completion_tokens':native.get('eval_count',0),
                                    'total_tokens':native.get('prompt_eval_count',0)+native.get('eval_count',0)}}
                result.stdout = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(result.stdout)))
            self.end_headers()
            self.wfile.write(result.stdout)
        except subprocess.TimeoutExpired:
            self.send_error(504, 'Kubernetes Ollama timed out')
        except (OSError, BrokenPipeError):
            self.close_connection = True


BRIDGE_TIMEOUT = int(os.environ.get('FACTORY_BRIDGE_TIMEOUT', '960'))


def main():
    port = int(os.environ.get('FACTORY_OLLAMA_BRIDGE_PORT', '11436'))
    ThreadingHTTPServer(('127.0.0.1', port), Handler).serve_forever()


if __name__ == '__main__':
    main()
