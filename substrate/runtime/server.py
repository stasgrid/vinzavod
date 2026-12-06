"""File health-check service, executed only inside a Substrate actor."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request


def validate_files(files):
    if not isinstance(files, list) or not 1 <= len(files) <= 3:
        raise ValueError('Expected 1..3 files')
    names = set()
    total = 0
    for item in files:
        if not isinstance(item, dict) or set(item) != {'path', 'content'}:
            raise ValueError('Each file requires path and content')
        name, content = item['path'], item['content']
        if name not in {'app.py', 'index.html', 'Dockerfile'} or name in names:
            raise ValueError('Invalid or duplicate path')
        if not isinstance(content, str) or '\x00' in content:
            raise ValueError('Invalid content')
        names.add(name)
        total += len(content.encode())
    if 'app.py' not in names or total > 96000:
        raise ValueError('Missing app.py or payload too large')
    return files


def check_app(payload):
    files = validate_files(payload.get('files'))
    if payload.get('port', 8080) != 8080 or payload.get('health_path', '/health') != '/health':
        raise ValueError('Only port 8080 and /health are supported')
    deadline = time.monotonic() + min(20, max(1, int(payload.get('timeout_seconds', 20))))
    with tempfile.TemporaryDirectory(prefix='job-') as directory:
        for item in files:
            if item['path'] != 'Dockerfile':
                (Path(directory) / item['path']).write_text(item['content'])
        process = subprocess.Popen([sys.executable, '-I', 'app.py'], cwd=directory,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True)
        try:
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError('Generated app exited before health check')
                try:
                    with urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=0.3) as response:
                        if response.status == 200:
                            return {'ok': True, 'health_status': 200, 'files': files,
                                    'runtime': 'agent-substrate-gvisor'}
                except OSError:
                    pass
                time.sleep(0.1)
            raise RuntimeError('Generated app health check timed out')
        finally:
            import os, signal
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(200 if self.path == '/readyz' else 404, {'ready': self.path == '/readyz'})

    def do_POST(self):
        if self.path != '/run':
            return self.reply(404, {'ok': False})
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 120000:
                raise ValueError('Invalid payload size')
            result = check_app(json.loads(self.rfile.read(size)))
            self.reply(200, result)
        except (ValueError, TypeError, RuntimeError, OSError) as error:
            self.reply(400, {'ok': False, 'error': str(error)})


if __name__ == '__main__':
    ThreadingHTTPServer(('0.0.0.0', 80), Handler).serve_forever()
