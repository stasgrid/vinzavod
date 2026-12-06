"""Wait for observable app readiness within the isolated OCI test container."""
from factory.cluster import command

PROBE = '''import subprocess,time,urllib.request,tempfile
errors=tempfile.TemporaryFile()
p=subprocess.Popen(['python','/app/service/app.py'],stdout=subprocess.DEVNULL,stderr=errors)
ready=False
try:
 deadline=time.monotonic()+25
 while time.monotonic()<deadline:
  if p.poll() is not None:break
  try:
   with urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=.5) as r:
    if r.status==200:
     print('HTTP /health 200',r.read(2048).decode(errors='replace'),flush=True);ready=True;break
  except OSError:pass
  time.sleep(.2)
 if not ready:
  errors.seek(0)
  raise RuntimeError('Application did not become ready: '+errors.read(2000).decode(errors='replace'))
finally:
 p.terminate()
 try:p.wait(timeout=2)
 except subprocess.TimeoutExpired:p.kill();p.wait()
'''

def verify_image(image):
    return command(['docker','run','--rm','--network=none','--read-only','--cap-drop=ALL','--security-opt=no-new-privileges','--memory=256m','--cpus=1','--pids-limit=64','--tmpfs','/tmp:rw,noexec,nosuid,size=32m',image,'python','-c',PROBE],timeout=40).decode(errors='replace')
