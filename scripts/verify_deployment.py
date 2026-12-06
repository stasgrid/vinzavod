"""Live infrastructure check. This authored fixture is explicitly not AI-generated."""
import json
from pathlib import Path
from factory.store import Store
from factory.pipeline import Pipeline
from factory.cluster import BASE_IMAGE

root=Path('/home/stanislavgrid/software-factory/verification')
store=Store(root)
task=store.create('Проверка инфраструктуры (тестовый сервис)','Авторский health probe, не генерация агента','factory-probe')
workspace=root/task['id']/'workspace';workspace.mkdir()
source='''from http.server import BaseHTTPRequestHandler, HTTPServer
import json,os
class Handler(BaseHTTPRequestHandler):
 def do_GET(self):
  payload=json.dumps({"status":"ok","service":"factory-infrastructure-probe","environment":os.getenv("APP_ENVIRONMENT","unknown")}).encode()
  self.send_response(200);self.send_header("Content-Type","application/json");self.end_headers();self.wfile.write(payload)
HTTPServer(("0.0.0.0",8080),Handler).serve_forever()
'''
(workspace/'app.py').write_text(source)
(workspace/'Dockerfile').write_text(f'FROM {BASE_IMAGE}\nUSER root\nWORKDIR /app/service\nCOPY --chown=10001:10001 . /app/service/\nUSER 10001\nEXPOSE 8080\nCMD ["python", "/app/service/app.py"]\n')
store.update(task['id'],status='building')
print('Infrastructure verification task',task['id'],flush=True)
try:
 Pipeline(store).build_and_deploy(task['id'],'development')
 print(json.dumps(store.get(task['id']),ensure_ascii=False,indent=2),flush=True)
except Exception:
 print(json.dumps(store.get(task['id'])['logs'],ensure_ascii=False,indent=2),flush=True)
 raise
