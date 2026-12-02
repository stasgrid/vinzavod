"""Reversible deployment utilities for the internal single-machine profile."""
import argparse
import base64
import hashlib
from urllib.parse import urlencode,urlsplit
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from deploy.apply import ROOT, PRIVATE

EDGE_IMAGE = 'nginxinc/nginx-unprivileged@sha256:f5116ed4606f3eb015dd4a8e28cb9b351476dc0ad4bc6e9f93b19cec130cdf03'
HOSTS = {'forge': 'platform.localhost', 'console': 'console.platform.localhost',
         'identity': 'id.platform.localhost', 'mlflow': 'mlflow.platform.localhost',
         'api': 'api.platform.localhost', 'observer': 'observer.platform.localhost'}
PUBLIC_PORT = 18443


def command(args, **kwargs):
    return subprocess.run(args, check=True, capture_output=True, **kwargs)


def preflight_manifest(manifest):
    """Reject an image drift before any Helm upgrade can mutate live resources."""
    import yaml
    images=[]
    def visit(value):
        if isinstance(value,dict):
            for key,item in value.items():
                if key=='image' and isinstance(item,str):images.append(item)
                else:visit(item)
        elif isinstance(value,list):
            for item in value:visit(item)
    for document in yaml.safe_load_all(manifest):visit(document)
    if not images:raise ValueError('Preflight found no workload images')
    for image in images:
        tag=image.rsplit('/',1)[-1]
        if ('latest' in tag.lower() or re.search(r'(?:^|[-.:])(dev|nightly|main|master)(?:$|[-.])',tag.lower())
                or (':' not in tag and '@sha256:' not in image)):
            raise ValueError('Preflight rejected development or unpinned image')
    return len(images)


def ensure_certificates(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    authority = directory.parent / (directory.name + '-authority')
    authority.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not (authority / 'ca.key').exists():
        command(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', str(authority / 'ca.key')])
        command(['openssl', 'req', '-new', '-x509', '-sha256', '-days', '3650', '-key', str(authority / 'ca.key'), '-out', str(authority / 'ca.crt'), '-subj', '/CN=AI Forge Internal Platform CA', '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign'])
    shutil.copyfile(authority / 'ca.crt', directory / 'ca.crt')
    (authority / 'ca.key').chmod(0o600)
    if not (directory / 'server.key').exists():
        command(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', str(directory / 'server.key')])
    if (directory / 'server.crt').exists():
        if subprocess.run(['openssl','x509','-checkend','2592000','-noout','-in',str(directory/'server.crt')],capture_output=True).returncode == 0:
            return
    command(['openssl','req','-new','-key',str(directory/'server.key'),'-out',str(directory/'server.csr'),'-subj','/CN=platform.localhost'])
    extensions = directory / 'extensions.cnf'
    extensions.write_text('basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=' + ','.join('DNS:'+host for host in HOSTS.values()) + '\n')
    command(['openssl','x509','-req','-sha256','-days','90','-in',str(directory/'server.csr'),'-CA',str(authority/'ca.crt'),'-CAkey',str(authority/'ca.key'),'-CAcreateserial','-out',str(directory/'server.crt'),'-extfile',str(extensions)])
    for path in directory.iterdir():
        if path.is_file(): path.chmod(0o600)
    command(['openssl','verify','-CAfile',str(directory/'ca.crt'),str(directory/'server.crt')])


def edge_configuration(edge_auth, settings):
    if not re.fullmatch(r'[A-Za-z0-9_\-]{24,128}', edge_auth):
        raise ValueError('Edge credential has an invalid format')
    override = settings.get('upstream_address')
    if override and not re.fullmatch(r'172\.29\.0\.1:[0-9]{2,5}', override):
        raise ValueError('Test upstream must stay on the private Docker gateway')
    address = lambda key: override or '172.29.0.1:' + ('19080' if key in ('forge','mlflow') else '11080' if key=='observer' else '18080')
    proxy = lambda key: f'proxy_set_header Host {HOSTS[key]}:{PUBLIC_PORT}; proxy_set_header X-Forwarded-Proto https; proxy_set_header X-Forwarded-Host $http_host; proxy_set_header X-Forwarded-For $remote_addr; proxy_set_header X-Forge-Identity ""; proxy_set_header X-Edge-Auth ""; proxy_set_header X-MLflow-Assistant-Delegation ""; proxy_pass http://{address(key)};'
    common = 'if (-f /config/maintenance.flag) { return 503; } limit_conn connections 40; add_header X-Content-Type-Options nosniff always; add_header Referrer-Policy no-referrer always; add_header Strict-Transport-Security "max-age=31536000" always;'
    blocks = []
    client=settings.get('forge_client_id')
    logout_path=settings.get('identity_logout_path','/oauth2/logout')
    logout_map=''
    if client:
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',client) or not re.fullmatch(r'/[A-Za-z0-9_/-]+',logout_path):
            raise ValueError('Invalid public logout client/path')
        relay=f'https://{HOSTS["console"]}:{PUBLIC_PORT}/auth/platform-logout'
        query=urlencode({'client_id':client,'post_logout_redirect_uri':relay})
        logout_map='map $arg_client_id $forge_logout_args { default $args; '+json.dumps(client)+' '+json.dumps(query)+'; }\n'
    for key, host in HOSTS.items():
        locations = 'location = /__healthz { access_log off; return 200 "ok\\n"; }\n'
        if key == 'mlflow':
            locations += 'location ~ ^/(api|ajax-api)/(2[.]0|3[.]0)/mlflow/(assistant|jobs)(/|$) { return 404; }\n'
            locations += f'''location = /__verify_mlflow {{
              internal; proxy_pass http://{address('forge')}/internal/auth/mlflow;
              proxy_pass_request_body off; proxy_set_header Content-Length "";
              proxy_set_header Host {HOSTS['forge']}:{PUBLIC_PORT};
              proxy_set_header X-Forwarded-Proto https;
              proxy_set_header X-Edge-Auth "{edge_auth}";
              proxy_set_header Cookie $http_cookie;
            }}
            location / {{
              if ($mlflow_csrf_reject) {{ return 403; }}
              auth_request /__verify_mlflow;
              auth_request_set $forge_identity $upstream_http_x_forge_identity;
              error_page 401 = @sign_in;
              proxy_set_header Host {host}:{PUBLIC_PORT};
              proxy_set_header X-Forge-Identity $forge_identity;
              proxy_set_header X-Edge-Auth ""; proxy_set_header X-MLflow-Assistant-Delegation "";
              proxy_set_header X-Forwarded-Proto https;
              proxy_set_header X-Forwarded-For $remote_addr;
              proxy_pass http://{address(key)};
            }}
            location /api/ {{
              if ($mlflow_csrf_reject) {{ return 403; }}
              auth_request /__verify_mlflow;
              auth_request_set $forge_identity $upstream_http_x_forge_identity;
              proxy_set_header Host {host}:{PUBLIC_PORT};
              proxy_set_header X-Forge-Identity $forge_identity;
              proxy_set_header X-Edge-Auth ""; proxy_set_header X-MLflow-Assistant-Delegation "";
              proxy_set_header X-Forwarded-Proto https;
              proxy_set_header X-Forwarded-For $remote_addr;
              proxy_pass http://{address(key)};
            }}
            location @sign_in {{ return 302 https://{HOSTS['forge']}:{PUBLIC_PORT}/auth/login; }}
            '''
        else:
            locations += 'location ^~ /internal/ { return 404; }\n'
            if key == 'identity':
                if client:
                    logout_proxy=proxy(key).replace(f'proxy_pass http://{address(key)};',f'proxy_pass http://{address(key)}{logout_path}?$forge_logout_args;')
                    locations += f'location = {logout_path} {{ error_log /dev/null; {logout_proxy} }}\n'
                locations += f'location ~ ^/(oauth2/|flow/) {{ error_log /dev/null; limit_req zone=sign_in burst=30 nodelay; {proxy(key)} }}\n'
            if key == 'forge':
                locations += f'location = /auth/callback {{ error_log /dev/null; {proxy(key)} }}\n'
            if key == 'console':
                if client:
                    script='fetch("/api/auth/openchoreo-auth/logout?env=development",{method:"POST",credentials:"include",headers:{"X-Requested-With":"XMLHttpRequest"},signal:AbortSignal.timeout(15000)}).then(r=>{if(!r.ok)throw Error("logout");location.replace("https://platform.localhost:18443/");}).catch(()=>{document.getElementById("status").textContent="Не удалось завершить сессию консоли. Обновите страницу для повторной попытки.";});'
                    body='<!doctype html><html lang="ru"><meta charset="utf-8"><title>Выход из платформы</title><p id="status">Завершаем сессию консоли…</p><script>'+script+'</script></html>'
                    sha=base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
                    csp="default-src 'none'; script-src 'sha256-"+sha+"'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
                    locations += 'location = /auth/platform-logout { default_type text/html; add_header Cache-Control "no-store" always; add_header Referrer-Policy "no-referrer" always; add_header X-Content-Type-Options "nosniff" always; add_header Strict-Transport-Security "max-age=31536000" always; add_header Content-Security-Policy '+json.dumps(csp)+' always; return 200 '+json.dumps(body,ensure_ascii=False)+'; }\n'
                locations += f'location ^~ /api/auth/ {{ error_log /dev/null; {proxy(key)} }}\n'
            locations += f'location / {{ {proxy(key)} }}\n'
        blocks.append(f'server {{ listen 8443 ssl; server_name {host};\n{common}\n{locations}\n}}')
    return (ROOT / 'deploy/edge.conf.template').read_text().replace('@@SERVERS@@', logout_map + '\n'.join(blocks))


def prepare_edge(directory, settings, edge_auth):
    os.umask(0o077)
    ensure_certificates(directory)
    (directory / 'nginx.conf').write_text(edge_configuration(edge_auth, settings))
    (directory / 'nginx.conf').chmod(0o600)


def start_edge():
    from deploy.identity_admin import load_profile
    profile = load_profile()
    directory = PRIVATE / 'edge'
    prepare_edge(directory, {'forge_client_id':profile['OIDC_CLIENT_ID'], 'identity_logout_path':urlsplit(profile.get('OIDC_LOGOUT_URL',profile['OIDC_ISSUER']+'/oauth2/logout')).path}, profile['EDGE_AUTH_TOKEN'])
    name = 'ai-forge-edge'
    exists = subprocess.run(['docker','inspect',name], capture_output=True).returncode == 0
    if exists:
        command(['docker','exec',name,'nginx','-t','-c','/config/nginx.conf'])
        command(['docker','exec',name,'nginx','-s','reload','-c','/config/nginx.conf'])
    else:
        command(['docker','run','-d','--name',name,'--restart','unless-stopped',
                 '--user','1000:1000','--read-only','--cap-drop=ALL','--security-opt=no-new-privileges',
                 '--memory','128m','--cpus','1','--pids-limit','128',
                 '--tmpfs','/tmp:rw,nosuid,nodev,size=32m','--network','openchoreo-private',
                 '-p','127.0.0.1:18443:8443','-p','172.29.0.1:18443:8443',
                 '-v',str(directory)+':/config:ro,Z','--entrypoint','nginx',EDGE_IMAGE,
                 '-c','/config/nginx.conf','-g','daemon off;'])
    nss = Path.home()/'.pki/nssdb'
    nss.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not (nss/'cert9.db').exists(): command(['certutil','-N','--empty-password','-d','sql:'+str(nss)])
    fingerprint=command(['openssl','x509','-in',str(directory/'ca.crt'),'-noout','-fingerprint','-sha256'],text=True).stdout.strip().split('=')[-1]
    nickname='AI Forge Internal Platform '+fingerprint.replace(':','')[:12]
    command(['certutil','-A','-d','sql:'+str(nss),'-n',nickname,'-t','C,,','-i',str(directory/'ca.crt')])
    print('Restricted HTTPS edge started; user NSS trust enrolled. CA SHA256:',fingerprint)


def configure_aliases(runtime_path=None):
    from deploy.apply import get, apply
    runtime=json.loads((runtime_path or ROOT/'generated/runtime.json').read_text())
    sources=[('thunder','thunder-httproute',HOSTS['identity']),
             ('openchoreo-control-plane','backstage',HOSTS['console']),
             ('openchoreo-control-plane','openchoreo-api',HOSTS['api']),
             ('openchoreo-observability-plane','observer',HOSTS['observer'])]
    for project,component,key in [('ai-lab','workbench','forge'),('ml-lab','mlflow','mlflow')]:
        namespace=runtime['namespaces'][project]
        source=next(x['metadata']['name'] for x in get('httproute',namespace=namespace)['items'] if x['metadata'].get('labels',{}).get('openchoreo.dev/component')==component)
        sources.append((namespace,source,HOSTS[key]))
    sources.append((runtime['namespaces']['ai-lab'],'ai-forge-home',HOSTS['forge']))
    for namespace,source,host in sources:
        item=get('httproute',source,namespace)
        spec=dict(item['spec'],hostnames=[host])
        name='internal-'+('workbench' if host==HOSTS['forge'] else 'mlflow' if host==HOSTS['mlflow'] else source)
        if source!='ai-forge-home':
            apply([{'apiVersion':item['apiVersion'],'kind':'HTTPRoute',
                    'metadata':{'name':name,'namespace':namespace,'labels':{'app.kubernetes.io/part-of':'internal-platform'}},'spec':spec}])
        if host in (HOSTS['forge'],HOSTS['console']):
            # Exact navigation routes outrank the native prefix route. APIs keep
            # their service paths while browser entry binds cookies to HTTPS.
            paths=['/','/auth/login'] if host==HOSTS['forge'] else ['/']
            redirect={'parentRefs':item['spec']['parentRefs'],'hostnames':item['spec']['hostnames'],
                'rules':[{'matches':[{'path':{'type':'Exact','value':path}} for path in paths],
                    'filters':[{'type':'RequestRedirect','requestRedirect':{'scheme':'https','hostname':host,
                        'port':PUBLIC_PORT,'statusCode':302}}]}]}
            apply([{'apiVersion':item['apiVersion'],'kind':'HTTPRoute',
                'metadata':{'name':'canonical-navigation-'+source,'namespace':namespace},'spec':redirect}])



def configure_native_identity():
    import yaml
    from deploy.identity_admin import HOSTS, load_profile, ThunderAdmin, save_profile
    from deploy.apply import INSTALL
    profile=load_profile();issuer=profile['OIDC_ISSUER'];console=f'https://{HOSTS["console"]}:{PUBLIC_PORT}'
    internal='http://thunder-service.thunder.svc.cluster.local:8090'
    directory=ROOT/'generated/production';directory.mkdir(parents=True,exist_ok=True)
    overrides={
      'thunder':{'setup':{'enabled':True},'deployment':{'strategy':{'rollingUpdate':{'maxSurge':0,'maxUnavailable':1}}},
          'configuration':{'server':{'publicUrl':issuer},'gateClient':{'hostname':HOSTS['identity'],'port':PUBLIC_PORT,'scheme':'https'},
                           'jwt':{'issuer':issuer,'validityPeriod':900},
                           'oauth':{'authorizationCode':{'validityPeriod':120},'authorizationRequest':{'validityPeriod':600},'refreshToken':{'validityPeriod':28800}},
                           'passkey':{'allowedOrigins':[profile['PUBLIC_URL'],console,issuer]}}},
      'openchoreo-control-plane':{'backstage':{'baseUrl':console,'appConfig':yaml.safe_load((ROOT/'docs/production/backstage-log-privacy.yaml').read_text())['backstage']['appConfig']},
          'openchoreoApi':{'config':{'server':{'publicUrl':f'https://{HOSTS["api"]}:{PUBLIC_PORT}'}}},
          'security':{'oidc':{'issuer':issuer,'jwksUrl':internal+'/oauth2/jwks','authorizationUrl':issuer+'/oauth2/authorize','tokenUrl':internal+'/oauth2/token'}}},
      'openchoreo-observability-plane':{'observer':{'cors':{'allowedOrigins':[console]},'extraEnvs':[{'name':'OBSERVER_BASE_URL','value':'http://observer.openchoreo.localhost:11080'},{'name':'AUTHZ_TIMEOUT','value':'30s'}]},
          'finOpsAgent':{'cors':{'allowedOrigins':[console]}},'rca':{'cors':{'allowedOrigins':[console]}},
          'security':{'oidc':{'issuer':issuer,'jwksUrl':internal+'/oauth2/jwks','tokenUrl':internal+'/oauth2/token','authServerBaseUrl':issuer}}},
    }
    admin=ThunderAdmin()
    old=admin.request('GET','/server-config/cors')
    rollback=Path((PRIVATE/'production-rollback-latest.txt').read_text().strip())
    if not (rollback/'thunder-cors.json').exists():(rollback/'thunder-cors.json').write_text(json.dumps(old,indent=2)+'\n')
    origins=[f'https://{host}:{PUBLIC_PORT}' for host in HOSTS.values()]
    admin.request('PUT','/server-config/cors',{'name':'cors','value':{'allowedOrigins':origins}})
    for release,values in overrides.items():
        path=directory/(release+'.yaml');path.write_text(yaml.safe_dump(values,sort_keys=False))
        if release=='thunder': chart_args=[str(INSTALL/'downloads/thunderid')]
        else: chart_args=['oci://ghcr.io/openchoreo/helm-charts/'+release,'--version','1.3.3']
        original_values=rollback/(release+'-values.yaml')
        helm=str(Path.home()/'.local/bin/helm')
        rendered=command([helm,'template',release,*chart_args,'-n',release,
                          '-f',str(original_values),'-f',str(path)],text=True).stdout
        preflight_manifest(rendered)
        command([helm,'upgrade',release,*chart_args,'-n',release,
                 '--reset-values','-f',str(original_values),'-f',str(path),'--wait','--timeout','5m'])
        print('Native HTTPS identity configuration ready:',release,flush=True)
    profile['native_identity_https']=True;save_profile(profile)
    configure_aliases()


def configure_runtime_identity():
    import base64
    import time
    from deploy.apply import credentials,seed_secret,sync_secret,get,apply
    from deploy.identity_admin import load_profile,save_profile
    profile=load_profile();runtime=json.loads((ROOT/'generated/runtime.json').read_text());base=credentials()
    namespace=runtime['namespaces'];tracker='http://mlflow.'+namespace['ml-lab']+'.svc.cluster.local:5000'
    workbench={key:base[key] for key in ('PLATFORM_TOKEN','SESSION_SECRET','MLFLOW_TRACKING_USERNAME','MLFLOW_TRACKING_PASSWORD')}
    workbench.update({'DATABASE_URL':'postgresql://workbench:'+base['APP_DB_PASSWORD']+'@'+runtime['database_host']+':5432/workbench',
                      'OLLAMA_URL':'http://ollama.'+namespace['ai-lab']+'.svc.cluster.local:11434', 'MLFLOW_TRACKING_URI':tracker,
                      'AUTH_MODE':'oidc', 'PUBLIC_URL':profile['PUBLIC_URL'], 'OIDC_ISSUER':profile['OIDC_ISSUER'],
                      'OIDC_AUTHORIZATION_URL':profile['OIDC_ISSUER']+'/oauth2/authorize',
                      'OIDC_TOKEN_URL':'http://thunder-service.thunder.svc.cluster.local:8090/oauth2/token',
                      'OIDC_JWKS_URL':'http://thunder-service.thunder.svc.cluster.local:8090/oauth2/jwks',
                      'OIDC_LOGOUT_URL':profile['OIDC_ISSUER']+'/oauth2/logout'})
    for key in ('OIDC_CLIENT_ID','OIDC_CLIENT_SECRET','SESSION_COOKIE_DOMAIN','SESSION_ENCRYPTION_KEY','EDGE_AUTH_TOKEN','MLFLOW_IDENTITY_KEY','WORKER_READ_TOKEN'):
        workbench[key]=profile[key]
    for key in ('OIDC_ADMIN_GROUPS','OIDC_EDITOR_GROUPS','OIDC_VIEWER_GROUPS'):workbench[key]=json.dumps(profile[key])
    mlflow={key:base[key] for key in ('MLFLOW_ADMIN_USERNAME','MLFLOW_ADMIN_PASSWORD','MLFLOW_FLASK_SERVER_SECRET_KEY')}
    mlflow.update({'MLFLOW_BACKEND_STORE_URI':'postgresql+psycopg://mlflow:'+base['MLFLOW_DB_PASSWORD']+'@'+runtime['database_host']+':5432/mlflow',
                   'MLFLOW_AUTH_DATABASE_URI':'postgresql+psycopg://mlflow:'+base['MLFLOW_DB_PASSWORD']+'@'+runtime['database_host']+':5432/mlflow_auth',
                   'MLFLOW_IDENTITY_KEY':profile['MLFLOW_IDENTITY_KEY']})
    seed_secret('workbench',workbench);seed_secret('mlflow',mlflow);seed_secret('worker',{'PLATFORM_TOKEN':profile['WORKER_READ_TOKEN']})
    targets=[(namespace['ai-lab'],'ai-workbench','ai-platform/workbench',workbench),
             (namespace['ml-lab'],'ai-mlflow','ai-platform/mlflow',mlflow),
             (namespace['developer-hub'],'ai-worker','ai-platform/worker',{'PLATFORM_TOKEN':profile['WORKER_READ_TOKEN']})]
    for ns,name,remote,data in targets:
        sync_secret(ns,name,remote,list(data))
        deadline=time.monotonic()+180
        while time.monotonic()<deadline:
            actual=get('secret',name,ns).get('data',{})
            if all(base64.b64decode(actual.get(k,'')).decode()==v for k,v in data.items()):break
            time.sleep(1)
        else:raise RuntimeError('ExternalSecret did not synchronize current private settings: '+name)
    apply([{'apiVersion':'networking.k8s.io/v1','kind':'NetworkPolicy','metadata':{'name':'forge-identity-backchannel','namespace':'thunder'},
            'spec':{'podSelector':{},'policyTypes':['Ingress'],'ingress':[{'from':[{
              'namespaceSelector':{'matchLabels':{'kubernetes.io/metadata.name':namespace['ai-lab']}},
              'podSelector':{'matchLabels':{'openchoreo.dev/component':'workbench'}}}],
              'ports':[{'protocol':'TCP','port':8090}]}]}}])
    runtime.update({'auth_mode':'oidc','workbench_url':profile['PUBLIC_URL'],'mlflow_public_url':f'https://{HOSTS["mlflow"]}:{PUBLIC_PORT}',
                    'console_url':f'https://{HOSTS["console"]}:{PUBLIC_PORT}'})
    (ROOT/'generated/runtime.json').write_text(json.dumps(runtime,indent=2)+'\n')
    profile['runtime_identity_configured']=True;save_profile(profile)
    print('OpenBao/ESO identity and restricted worker settings synchronized; public runtime metadata updated.')


def configure_native_log_privacy():
    # Preserve all current release settings; this changes only supported logging
    # configuration. Raw query access records are replaced by URI-only edge logs.
    directory=PRIVATE/'production-log-privacy';directory.mkdir(mode=0o700,exist_ok=True)
    values=directory/'control-plane-values-before.yaml'
    helm=str(Path.home()/'.local/bin/helm')
    current=directory/'control-plane-current-values.yaml'
    current.write_bytes(command([helm,'get','values','openchoreo-control-plane','-n','openchoreo-control-plane','--all','-o','yaml']).stdout)
    current.chmod(0o600)
    if not values.exists():
        shutil.copyfile(current,values);values.chmod(0o600)
    chart=['oci://ghcr.io/openchoreo/helm-charts/openchoreo-control-plane','--version','1.3.3']
    files=['-f',str(current),'-f',str(ROOT/'docs/production/backstage-log-privacy.yaml')]
    rendered=command([helm,'template','openchoreo-control-plane',*chart,'-n','openchoreo-control-plane',*files],text=True).stdout
    preflight_manifest(rendered)
    command([helm,'upgrade','openchoreo-control-plane',*chart,'-n','openchoreo-control-plane','--reset-values',*files,'--wait','--timeout','5m'])
    print('Native request query logging disabled; application/audit/error records retained.')


def harden_projects():
    from deploy.apply import get,kube
    version=json.loads(kube('version','-o','json'))['serverVersion']
    pinned='v'+version['major']+'.'+version['minor'].rstrip('+')
    for binding in get('projectreleasebindings')['items']:
        if binding['spec'].get('owner',{}).get('projectName') not in ('ai-lab','ml-lab','developer-hub'):continue
        namespace=binding.get('status',{}).get('namespace')
        if not namespace:continue
        kube('label','ns',namespace,'pod-security.kubernetes.io/enforce=restricted',
             'pod-security.kubernetes.io/enforce-version='+pinned,
             'pod-security.kubernetes.io/audit=restricted','pod-security.kubernetes.io/audit-version='+pinned,'--overwrite')
    print('Owned project namespaces enforce restricted Pod Security',pinned)


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='phase', required=True)
    prepare = sub.add_parser('prepare-edge')
    prepare.add_argument('--directory', type=Path, default=PRIVATE/'edge')
    prepare.add_argument('--settings', type=Path)
    prepare.add_argument('--edge-auth-file', type=Path, required=True)
    preflight=sub.add_parser('preflight');preflight.add_argument('--manifest',type=Path,required=True)
    sub.add_parser('start-edge')
    aliases=sub.add_parser('aliases');aliases.add_argument('--runtime',type=Path)
    sub.add_parser('native-identity')
    sub.add_parser('runtime-identity')
    sub.add_parser('harden-projects')
    sub.add_parser('native-log-privacy')
    args = parser.parse_args()
    if args.phase == 'prepare-edge':
        settings = json.loads(args.settings.read_text()) if args.settings else {}
        prepare_edge(args.directory, settings, args.edge_auth_file.read_text().strip())
        print('Private TLS edge configuration prepared:', args.directory)
    elif args.phase == 'preflight': print('Preflight verified images:',preflight_manifest(args.manifest.read_text()))
    elif args.phase == 'start-edge': start_edge()
    elif args.phase == 'aliases': configure_aliases(args.runtime)
    elif args.phase == 'native-identity': configure_native_identity()
    elif args.phase == 'runtime-identity': configure_runtime_identity()
    elif args.phase == 'harden-projects': harden_projects()
    elif args.phase == 'native-log-privacy': configure_native_log_privacy()


if __name__ == '__main__': main()
