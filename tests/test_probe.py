"""Regression: a healthy app may need more than two seconds to start."""
import subprocess
from uuid import uuid4
from factory.probe import verify_image


def test_probe_waits_for_real_delayed_readiness(tmp_path):
    image='software-factory/probe-test:'+uuid4().hex[:10]
    (tmp_path/'app.py').write_text('''import time
from http.server import BaseHTTPRequestHandler,HTTPServer
time.sleep(3)
class H(BaseHTTPRequestHandler):
 def do_GET(self):
  self.send_response(200);self.end_headers();self.wfile.write(b'ok')
HTTPServer(('0.0.0.0',8080),H).serve_forever()
''')
    (tmp_path/'Dockerfile').write_text('FROM python:3.12-alpine\nWORKDIR /app/service\nCOPY app.py .\nUSER 65534:65534\n')
    try:
        subprocess.run(['docker','build','--network=none','-t',image,str(tmp_path)],check=True,capture_output=True,timeout=60)
        assert 'HTTP /health 200' in verify_image(image)
    finally:
        subprocess.run(['docker','image','rm',image],capture_output=True,timeout=30)
