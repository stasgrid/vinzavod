"""Live infrastructure check using an authored application fixture."""
import json
from pathlib import Path

from factory.pipeline import Pipeline
from factory.store import Store, now

root = Path('/home/stanislavgrid/software-factory/verification')
store = Store(root)
task = store.create('Проверка инфраструктуры (тестовый сервис)', 'Авторский health probe, не генерация агента',
                    'factory-probe', execution_mode='single')
source = '''from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/health':
            payload = json.dumps({'status':'ok', 'environment':os.getenv('APP_ENVIRONMENT', 'unknown')}).encode()
            content_type = 'application/json'
        elif self.path == '/':
            payload = b'<!doctype html><title>Factory probe</title><p>Ready</p>'
            content_type = 'text/html'
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.end_headers()
        self.wfile.write(payload)

HTTPServer(('0.0.0.0', 8080), Handler).serve_forever()
'''
pipeline = Pipeline(store)
files = [{'path':'app.py', 'content':source}]
print('Infrastructure verification task', task['id'], flush=True)
try:
    validation = pipeline.validate_sources(files)
    store.update(task['id'], files=files, validation=validation, status='building', approved_at=now())
    pipeline.build_and_deploy(task['id'], 'development')
    print(json.dumps(store.get(task['id']), ensure_ascii=False, indent=2), flush=True)
except Exception as error:
    store.update(task['id'], status='failed', error=str(error))
    print(json.dumps(store.get(task['id'])['logs'], ensure_ascii=False, indent=2), flush=True)
    raise
