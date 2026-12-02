"""Exercise the deployed TLS/proxy seam with real NGINX and external HTTP doubles."""
import json
from pathlib import Path
import socket
import ssl
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

EDGE_IMAGE = 'nginxinc/nginx-unprivileged@sha256:f5116ed4606f3eb015dd4a8e28cb9b351476dc0ad4bc6e9f93b19cec130cdf03'
ROOT = Path(__file__).resolve().parents[1]


def test_private_tls_edge_strips_forged_identity_and_requires_session(tmp_path):
    seen = []
    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_GET(self):
            if self.path.startswith('/internal/auth/mlflow'):
                assert self.headers.get('X-Edge-Auth') == 'test-edge-secret-not-production'
                self.send_response(204 if self.headers.get('Cookie') == 'workbench_session=valid' else 401)
                if self.headers.get('Cookie') == 'workbench_session=valid':
                    self.send_header('X-Forge-Identity', 'validated-test-identity')
                self.end_headers(); return
            seen.append(dict(self.headers, _path=self.path))
            self.send_response(200); self.end_headers(); self.wfile.write(b'{"upstream":"ok"}')
    upstream = ThreadingHTTPServer(('0.0.0.0', 0), Upstream)
    thread = threading.Thread(target=upstream.serve_forever, daemon=True); thread.start()
    name = 'forge-edge-test-' + uuid.uuid4().hex[:8]
    try:
        secret = tmp_path/'edge-secret'; secret.write_text('test-edge-secret-not-production')
        config = tmp_path/'edge.json'
        config.write_text(json.dumps({'upstream_address': '172.29.0.1:' + str(upstream.server_port), 'forge_client_id':'test-forge-client', 'identity_logout_path':'/oauth2/logout'}))
        subprocess.run(['python', '-m', 'deploy.internal', 'prepare-edge', '--directory', str(tmp_path), '--settings', str(config), '--edge-auth-file', str(secret)], cwd=ROOT, check=True, capture_output=True)
        subprocess.run(['docker','run','-d','--rm','--name',name,'--user','1000:1000','--read-only','--cap-drop=ALL','--security-opt=no-new-privileges','--tmpfs','/tmp:rw,nosuid,nodev,size=32m','--network','openchoreo-private','-p','127.0.0.1::8443','-v',str(tmp_path)+':/config:ro,Z','--entrypoint','nginx',EDGE_IMAGE,'-c','/config/nginx.conf','-g','daemon off;'], check=True, capture_output=True)
        port = int(subprocess.check_output(['docker','port',name,'8443/tcp'],text=True).strip().rsplit(':',1)[1])
        assert not (tmp_path/'ca.key').exists(), 'CA signing key must stay outside the edge mount'
        context = ssl.create_default_context(cafile=str(tmp_path/'ca.crt'))
        def request(host, path='/', headers=None, method='GET'):
            with context.wrap_socket(socket.create_connection(('127.0.0.1',port),timeout=5),server_hostname=host) as conn:
                values={'Host':host+':18443','Connection':'close',**(headers or {})}
                conn.sendall((method+' '+path+' HTTP/1.1\r\n'+''.join(k+': '+v+'\r\n' for k,v in values.items())+'\r\n').encode())
                data=b''
                while chunk:=conn.recv(65536):data+=chunk
                return data
        for _ in range(60):
            try:
                if b'200 OK' in request('platform.localhost','/__healthz'):break
            except OSError:time.sleep(.1)
        else:raise AssertionError('HTTPS edge failed to start')
        denied=request('mlflow.platform.localhost','/api/probe',{'X-Forge-Identity':'forged'})
        assert b'401' in denied and not seen
        cross_origin=request('mlflow.platform.localhost','/api/probe',{'Cookie':'workbench_session=valid','Origin':'https://evil.example'},method='POST')
        assert b'403' in cross_origin and not seen
        accepted=request('mlflow.platform.localhost','/api/probe',{'Cookie':'workbench_session=valid','X-Forge-Identity':'forged','X-Edge-Auth':'caller-controlled','X-MLflow-Assistant-Delegation':'caller-credential'})
        assert b'200 OK' in accepted
        assert seen[-1].get('X-Forge-Identity')=='validated-test-identity'
        assert not seen[-1].get('X-Edge-Auth')
        assert not seen[-1].get('X-MLflow-Assistant-Delegation')
        request('platform.localhost','/api/probe',{'X-Forge-Identity':'forged','X-Edge-Auth':'caller-controlled'})
        assert not seen[-1].get('X-Forge-Identity') and not seen[-1].get('X-Edge-Auth')
        assert request('platform.localhost','/__healthz',{'Host':'evil.example'})==b''
        request('id.platform.localhost','/oauth2/logout?client_id=test-forge-client&post_logout_redirect_uri=https%3A%2F%2Fplatform.localhost%3A18443%2F')
        assert 'post_logout_redirect_uri=https%3A%2F%2Fconsole.platform.localhost%3A18443%2Fauth%2Fplatform-logout' in seen[-1]['_path']
        relay=request('console.platform.localhost','/auth/platform-logout?return_to=https://evil.example')
        assert b'/api/auth/openchoreo-auth/logout?env=development' in relay
        assert b'https://platform.localhost:18443/' in relay and b'evil.example' not in relay
        assert b'Content-Security-Policy:' in relay
        inspect=json.loads(subprocess.check_output(['docker','inspect',name],text=True))[0]
        assert all(x['HostIp']=='127.0.0.1' for values in inspect['HostConfig']['PortBindings'].values() for x in values)
        assert inspect['HostConfig']['ReadonlyRootfs'] and not inspect['HostConfig']['Privileged']
    finally:
        subprocess.run(['docker','rm','-f',name],capture_output=True)
        upstream.shutdown(); upstream.server_close(); thread.join()


def test_preflight_refuses_development_images_before_upgrade(tmp_path):
    chart=tmp_path/'rendered.yaml'
    chart.write_text('apiVersion: apps/v1\nkind: Deployment\nspec:\n  template:\n    spec:\n      containers:\n        - name: controller\n          image: ghcr.io/openchoreo/controller:0.0.0-latest-dev\n')
    result=subprocess.run(['python','-m','deploy.internal','preflight','--manifest',str(chart)],cwd=ROOT,capture_output=True,text=True)
    assert result.returncode!=0 and 'development' in result.stderr.lower()
    chart.write_text(chart.read_text().replace('0.0.0-latest-dev','1.3.3'))
    result=subprocess.run(['python','-m','deploy.internal','preflight','--manifest',str(chart)],cwd=ROOT,capture_output=True,text=True)
    assert result.returncode==0,result.stderr


def test_alias_cli_redirects_all_existing_forge_entry_hosts(tmp_path):
    import os
    runtime=tmp_path/'runtime.json';runtime.write_text(json.dumps({'namespaces':{'ai-lab':'ai','ml-lab':'ml'}}))
    fixture=tmp_path/'routes.json';routes={}
    for ns,name,host,component in [('thunder','thunder-httproute','thunder.openchoreo.localhost',None),('openchoreo-control-plane','backstage','openchoreo.localhost',None),('openchoreo-control-plane','openchoreo-api','api.openchoreo.localhost',None),('openchoreo-observability-plane','observer','observer.openchoreo.localhost',None),('ai','workbench-route','component.openchoreoapis.localhost','workbench'),('ai','ai-forge-home','ai.localhost',None),('ml','mlflow-route','mlflow.openchoreoapis.localhost','mlflow')]:
        routes[ns+'/'+name]={'apiVersion':'gateway.networking.k8s.io/v1','kind':'HTTPRoute','metadata':{'name':name,'namespace':ns,'labels':{'openchoreo.dev/component':component} if component else {}},'spec':{'hostnames':[host],'parentRefs':[{'name':'gateway-default','namespace':ns}],'rules':[{'matches':[{'path':{'type':'PathPrefix','value':'/'}}],'backendRefs':[{'name':'service','port':8080}]}]}}
    fixture.write_text(json.dumps(routes));output=tmp_path/'applied.jsonl'
    cli=tmp_path/'.local/bin/kubectl';cli.parent.mkdir(parents=True)
    cli.write_text('''#!/usr/bin/python
import json,os,sys
from pathlib import Path
args=sys.argv[3:];routes=json.loads(Path(os.environ['ROUTES']).read_text())
if args[0]=='get':
 ns=args[args.index('-n')+1]
 print(json.dumps(routes[ns+'/'+args[2]] if args[2]!='-n' else {'items':[v for k,v in routes.items() if k.startswith(ns+'/')]}))
elif args[0]=='apply':
 with Path(os.environ['APPLIED']).open('a') as f:f.write(json.dumps(json.load(sys.stdin))+'\\n')
 print('applied')
else:raise SystemExit(1)
''');cli.chmod(0o700)
    result=subprocess.run(['python','-m','deploy.internal','aliases','--runtime',str(runtime)],cwd=ROOT,env=dict(os.environ,HOME=str(tmp_path),ROUTES=str(fixture),APPLIED=str(output)),capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    objects=[item for line in output.read_text().splitlines() for item in json.loads(line)['items']]
    redirects={tuple(x['spec']['hostnames']):x for x in objects if x['metadata']['name'].startswith('canonical-navigation-')}
    for old in ('ai.localhost','component.openchoreoapis.localhost'):
        rule=redirects[(old,)]['spec']['rules'][0]
        assert {x['path']['value'] for x in rule['matches']}=={'/','/auth/login'}
        assert rule['filters'][0]['requestRedirect']=={'scheme':'https','hostname':'platform.localhost','port':18443,'statusCode':302}
