"""Download a small Ollama model using host DNS, verify hashes, stream into its pod.

No host Ollama installation/server. Fixed model tag and paths; no credentials.
"""
import hashlib
import json
import os
import subprocess
import urllib.request

PREFIX = ['docker','exec','-i','k3d-openchoreo-server-0','kubectl','exec','-i',
          '-n','dp-default-ai-lab-development-d268a76e','deploy/ollama-development-eb736a75','--']
TAG = os.environ.get('FACTORY_INSTALL_MODEL', '1.7b')
if TAG not in {'1.7b', '4b-instruct'}:
    raise ValueError('Only bounded local model downloads are supported')
BASE = '/models'


def main():
    url = 'https://registry.ollama.ai/v2/library/qwen3/manifests/' + TAG
    with urllib.request.urlopen(url, timeout=30) as response:
        manifest = response.read()
    document = json.loads(manifest)
    subprocess.run(PREFIX+['mkdir','-p',BASE+'/blobs',BASE+'/manifests/registry.ollama.ai/library/qwen3'],check=True)
    for layer in [document['config'],*document['layers']]:
        digest = layer['digest']
        assert digest.startswith('sha256:') and len(digest)==71
        path = BASE+'/blobs/'+digest.replace(':','-')
        existing = subprocess.run(PREFIX+['test','-f',path],capture_output=True)
        if existing.returncode == 0:
            print('Existing blob',digest[:19],flush=True); continue
        print('Downloading verified blob', layer['size'],flush=True)
        sha = hashlib.sha256()
        process = subprocess.Popen(PREFIX+['sh','-c','cat > '+path+'.partial'],stdin=subprocess.PIPE)
        count=0
        try:
            with urllib.request.urlopen('https://registry.ollama.ai/v2/library/qwen3/blobs/'+digest,timeout=60) as response:
                while chunk:=response.read(1024*1024):
                    sha.update(chunk); process.stdin.write(chunk); count+=len(chunk)
            process.stdin.close()
            if process.wait(timeout=60) or sha.hexdigest()!=digest.split(':')[1] or count != layer['size']:
                raise RuntimeError('Model blob verification failed')
            subprocess.run(PREFIX+['mv',path+'.partial',path],check=True)
        except BaseException:
            process.kill(); process.wait(); raise
    subprocess.run(PREFIX+['sh','-c','cat > '+BASE+'/manifests/registry.ollama.ai/library/qwen3/'+TAG],input=manifest,check=True)
    print('Installed qwen3:'+TAG,flush=True)


if __name__=='__main__': main()
