"""Actual OpenChoreo control-plane operations over Docker exec, avoiding host VPN routes."""
import base64
import http.client
import io
import json
from pathlib import Path, PurePosixPath
import subprocess
import time

from factory import e2b_runtime, model

NODE='k3d-openchoreo-server-0'
PROJECT='software-factory'
BASE_IMAGE='python:3.12-alpine'
API='openchoreo.dev/v1alpha1'
POSTGRES_COMPONENT_TYPE = 'factory-postgres-api'

def command(args, data=None, timeout=60):
    result=subprocess.run(args,input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors='replace')[-3000:] or result.stdout.decode(errors='replace')[-3000:])
    return result.stdout

def kube(*args, data=None, timeout=60):
    return command(['docker','exec','-i',NODE,'kubectl',*args],data,timeout)

def get(kind,name=None,namespace='default'):
    return json.loads(kube('get',kind,*([name] if name else []),'-n',namespace,'-o','json'))

def apply(docs):
    return kube('apply','-f','-',data=json.dumps({'apiVersion':'v1','kind':'List','items':docs}).encode()).decode()

def document(kind,name,spec):
    return {'apiVersion':API,'kind':kind,'metadata':{'name':name,'namespace':'default'},'spec':spec}

def validate_files(files):
    if not files or len(files)>30: raise ValueError('Агент должен вернуть от 1 до 30 файлов')
    seen=set()
    for f in files:
        if f.get('path') not in {'app.py','index.html','Dockerfile'}: raise ValueError('Разрешены только app.py, index.html и Dockerfile')
        path=PurePosixPath(f['path'])
        if path.is_absolute() or '..' in path.parts or not path.parts or '\\' in f['path'] or str(path) in seen:
            raise ValueError('Недопустимый путь файла')
        if len(f['content'])>300000: raise ValueError('Файл превышает лимит 300 КБ')
        seen.add(str(path))
    return files

def manifests(name,image,title,*,database=False):
    component_type = POSTGRES_COMPONENT_TYPE if database else 'python-inference-api'
    parameters = {'healthPath':'/health', 'dnsNdots':1} if database else {'healthPath':'/health'}
    c=document('Component',name,{'owner':{'projectName':PROJECT},'autoDeploy':True,'componentType':{'kind':'ClusterComponentType','name':f'deployment/{component_type}'},'parameters':parameters})
    c['metadata']['annotations']={'openchoreo.dev/display-name':title}
    w=document('Workload',name,{'owner':{'projectName':PROJECT,'componentName':name},'container':{'image':image,'command':['python','/app/service/app.py']},'endpoints':{'http':{'type':'HTTP','port':8080,'visibility':['external']}}})
    return [c,w]

def ensure_postgres_component_type():
    api_type = json.loads(kube('get','clustercomponenttype','python-inference-api','-o','json'))
    spec = api_type['spec']
    parameters = spec['parameters']['openAPIV3Schema']['properties']
    parameters.pop('secretName', None)
    parameters['dnsNdots'] = {'type':'integer','enum':[1],'default':1}
    deployment = next(resource['template'] for resource in spec['resources'] if resource['id'] == 'deployment')
    pod = deployment['spec']['template']['spec']
    pod['dnsConfig'] = {'options':[{'name':'ndots','value':'${string(parameters.dnsNdots)}'}]}
    container = pod['containers'][0]
    container['envFrom'] = '${dyn(configurations.toContainerEnvFrom()) + [{"secretRef": {"name": metadata.componentName + "-db"}}]}'
    apply([{'apiVersion':API,'kind':'ClusterComponentType','metadata':{'name':POSTGRES_COMPONENT_TYPE},'spec':spec}])

def ensure_project():
    docs=[document('Project',PROJECT,{'deploymentPipelineRef':{'name':'default'},'type':{'kind':'ClusterProjectType','name':'default'}})]
    for env in ('development','staging','production'):
        docs.append(document('ProjectReleaseBinding',PROJECT+'-'+env,{'owner':{'projectName':PROJECT},'environment':env}))
    apply(docs)

def wait_for(fn,description,timeout=240):
    deadline=time.monotonic()+timeout
    last=None
    while time.monotonic()<deadline:
        try:
            value=fn()
            if value:return value
        except Exception as e:last=str(e)
        time.sleep(2)
    raise RuntimeError(f'{description}: истекло время ожидания. {last or ""}')

def ready(obj):
    return any(c['type']=='Ready' and c['status']=='True' and c.get('observedGeneration',obj['metadata'].get('generation'))==obj['metadata'].get('generation') for c in obj.get('status',{}).get('conditions',[]))

def deploy_component(name,image,title,environment,log,release=None,*,database=False,environment_checks=False):
    ensure_project()
    ns = wait_for(lambda:get('projectreleasebinding',PROJECT+'-'+environment).get('status',{}).get('namespace'),
                  'Подготовка пространства OpenChoreo',90)
    if database:
        from factory import postgres
        ensure_postgres_component_type()
        postgres.ensure_database(ns, name, log)
    if not release:
        log(apply(manifests(name,image,title,database=database)))
        release=wait_for(lambda:get('component',name).get('status',{}).get('latestRelease',{}).get('name'),'Создание ComponentRelease',120)
    binding=document('ReleaseBinding',name+'-'+environment,{'owner':{'projectName':PROJECT,'componentName':name},'environment':environment,'releaseName':release,'componentTypeEnvironmentConfigs':{'resources':{'requests':{'cpu':'25m','memory':'64Mi'},'limits':{'cpu':'500m','memory':'256Mi'}}}})
    log(apply([binding]))
    wait_for(lambda:ready(get('releasebinding',name+'-'+environment)),'Готовность ReleaseBinding',300)
    response=wait_for(lambda:health(ns,name),'HTTP /health',90)
    log(f'OpenChoreo ReleaseBinding Ready; /health: {response[:500]}')
    deployment = {'environment':environment,'namespace':ns,'release':release,'status':'running'}
    if environment_checks:
        checks = [{'name':'Приложение отвечает','status':200}]

        def homepage():
            code, headers, body = proxy_service(ns,name,'GET','/')
            content_type = next((value for key,value in headers.items() if key.lower() == 'content-type'), '')
            return code == 200 and 'text/html' in content_type and bool(body)

        wait_for(homepage, 'Проверка главной страницы', 30)
        checks.append({'name':'Главная страница открывается','status':200})
        if database:
            wait_for(lambda:proxy_service(ns,name,'GET','/readyz')[0] == 200, 'Проверка подключения PostgreSQL',60)
            checks.append({'name':'Подключение PostgreSQL','status':200})
        log('Проверки среды пройдены. '+', '.join(check['name'] for check in checks))
        deployment.update(tests_passed=True, checks=checks)
    if database:
        deployment['database'] = 'postgres'
    return deployment

def service_ip(namespace,name):
    return get('service',name,namespace)['spec']['clusterIP']

def proxy_service(namespace,name,method,path,body=b'',headers=None):
    if '\r' in path or '\n' in path:raise ValueError('Invalid HTTP path')
    pods=json.loads(kube('get','pods','-n',namespace,'-l','openchoreo.dev/component='+name,'-o','json'))['items']
    pod=next((p['metadata']['name'] for p in pods if p.get('status',{}).get('phase')=='Running'),None)
    if not pod:raise RuntimeError('Нет работающего pod приложения')
    payload=json.dumps({'method':method,'path':path,'body':base64.b64encode(body).decode(),'content_type':(headers or {}).get('content-type','application/json')}).encode()
    script="""import sys,json,base64,urllib.request,urllib.error
r=json.load(sys.stdin)
req=urllib.request.Request('http://127.0.0.1:8080'+r['path'],data=base64.b64decode(r['body']) if r['body'] else None,method=r['method'],headers={'Content-Type':r['content_type']})
try: response=urllib.request.urlopen(req,timeout=15)
except urllib.error.HTTPError as e: response=e
print(json.dumps({'status':response.status,'headers':dict(response.headers),'body':base64.b64encode(response.read(4194304)).decode()}))
"""
    raw=kube('exec','-i','-n',namespace,pod,'--','python','-c',script,data=payload,timeout=25)
    response=json.loads(raw)
    kept={k:v for k,v in response['headers'].items() if k.lower() in ('content-type','cache-control','location')}
    kept['Content-Security-Policy']="sandbox allow-scripts allow-forms; default-src 'self' 'unsafe-inline' data:; connect-src 'self'"
    kept['X-Content-Type-Options']='nosniff'
    return response['status'],kept,base64.b64decode(response['body'])

def health(namespace,name):
    code,_,payload=proxy_service(namespace,name,'GET','/health')
    if code != 200:
        return None
    return payload.decode(errors='replace') or 'HTTP 200'

OPENHANDS_URL = 'http://127.0.0.1:8791/'


def _reachable(url):
    try:
        with __import__('httpx').Client(trust_env=False, timeout=2) as client:
            return client.get(url).status_code < 500
    except Exception:
        return False


_cached={'at':0,'value':None}
def read_status(path,default):
    try:
        value=json.loads(path.read_text())
        return value if isinstance(value,dict) else default
    except (OSError,ValueError):return default

def status():
    platform = _platform_status()
    configured = e2b_runtime.configured()
    detail = ('Подключение настроено. Доступ к песочнице проверяется при запуске.'
              if configured else 'Фабрика ждёт настройки подключения к E2B на сервере.')
    e2b = {'name':'E2B','status':'available' if configured else 'pending','detail':detail}
    return {
        **platform,
        'components': [*platform['components'], e2b],
        'e2b': {'configured':configured, 'available':configured, 'detail':detail,
                'dashboard_url':e2b_runtime.dashboard_url()},
    }


def _platform_status():
    if time.monotonic()-_cached['at']<15 and _cached['value']:return _cached['value']
    components=[]
    try:
        nodes=json.loads(kube('get','nodes','-o','json',timeout=8))
        node_ready=any(any(c['type']=='Ready' and c['status']=='True' for c in n.get('status',{}).get('conditions',[])) for n in nodes['items'])
        controller = json.loads(kube('get', 'deployment', 'controller-manager',
                                     '-n', 'openchoreo-control-plane', '-o', 'json', timeout=8))
        controller_status = controller['status']
        reconciled = controller_status.get('observedGeneration', 0) >= controller['metadata']['generation']
        up = node_ready and reconciled and controller_status.get('availableReplicas', 0) > 0
        deployment_detail = ('Контроллер выпусков готов' if up else
                             'Контроллер выпусков не готов' if node_ready else 'Узел Kubernetes не готов')
    except Exception:
        up, deployment_detail = False, 'Не удалось проверить контроллер выпусков'
    components.append({'name':'OpenChoreo','status':'ready' if up else 'error','detail':deployment_detail})
    substrate_file=Path(__file__).resolve().parents[1]/'substrate/status.json'
    substrate=read_status(substrate_file,{'status':'pending','detail':'Установка изолированного runtime выполняется'})
    substrate['diagnostic_detail']=substrate.get('detail','')
    if substrate.get('status')=='pending':substrate['detail']='Среда изоляции устанавливается и проходит проверку запуска заданий'
    elif substrate.get('status')=='ready':substrate['detail']='Изолированное выполнение кода в gVisor · Agent Substrate'
    if substrate.get('status')=='ready':
        try:
            command(['systemctl','--user','is-active','substrate-bootstrap.service','substrate-relay@api.service','substrate-relay@registry.service'],timeout=3)
            probe=json.loads(command([str(Path.home()/'.local/bin/kubectl'),'--kubeconfig',str(substrate_file.parent/'kubeconfig'),'get','pods','-n','factory','-o','json','--request-timeout=3s'],timeout=5))
            if not any(p.get('status',{}).get('phase')=='Running' and any(c.get('ready') for c in p.get('status',{}).get('containerStatuses',[])) for p in probe.get('items',[])):
                raise RuntimeError('Нет готовых исполнителей')
        except Exception:
            substrate.update(status='error',detail='Среда изоляции недоступна: проверьте службы и исполнителей Substrate')
    components.append({'name':'Agent Substrate',**substrate})
    remote_file=Path(__file__).resolve().parents[1]/'remote/status.json'
    remote=read_status(remote_file,{'status':'pending','detail':'Настройка защищённого RDP'})
    value = {
        'openhands': {'url': OPENHANDS_URL, 'available': _reachable(OPENHANDS_URL)},
        'components': components,
        'model': {'name':model.local_name(), 'available':model.local_available()},
        'openai_model': {'name':model.openai_name(), 'connected':model.openai_configured()},
        'codex_model': {'name':model.codex_name(), 'available':model.codex_available()},
        'deployment': {'available':up, 'detail':deployment_detail},
        'remote': remote,
    }
    _cached.update(at=time.monotonic(),value=value)
    return value
