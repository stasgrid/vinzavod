"""Local factory portal; access remotely through the authenticated desktop tunnel."""
import io
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import os
import threading
import zipfile
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from factory import kata_runtime, model, parallel_checks, repository
from factory.store import Store, now
from factory.devops import kata_verified, legacy_validation
from factory.sandbox_checks import MISSING_DOCUMENTS_SCENARIO

ROOT = Path(__file__).resolve().parents[1]
class TaskProfile(BaseModel):
    model_provider: Literal['qwen4', 'codex', 'ollama', 'openai'] = 'qwen4'
    execution_mode: Literal['single', 'swarm'] = 'swarm'
    database: Literal['ephemeral', 'postgres'] = 'ephemeral'
    autopilot: bool = False

    @model_validator(mode='after')
    def check_profile(self):
        if self.database == 'postgres' and self.execution_mode != 'swarm':
            raise ValueError('Для PostgreSQL выберите команду агентов')
        return self

class RepositoryInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=100)
    branch: str = Field(min_length=1, max_length=255)
    sha: str = Field(pattern=r'^[0-9a-fA-F]{40}$')

    @field_validator('name')
    @classmethod
    def check_name(cls, value):
        return repository.validate_name(value)

    @field_validator('branch')
    @classmethod
    def check_branch(cls, value):
        return repository.validate_branch(value)

    @field_validator('sha')
    @classmethod
    def normalize_sha(cls, value):
        return value.lower()


class BranchInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source_branch: str
    source_sha: str
    name: str


class TaskInput(TaskProfile):
    business_scenario: Literal['missing-documents-v1'] | None = None
    title: str = Field(min_length=1, max_length=160)
    prompt: str = Field(min_length=1, max_length=12000)
    slug: str = Field(pattern=r'^[a-z][a-z0-9-]{1,35}$')
    start: bool = True
    repository: RepositoryInput | None = None
class HarnessInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    execution_mode: Literal['single', 'swarm'] = 'swarm'


class DeployInput(BaseModel):
    environment: str = Field(pattern=r'^(development|staging|production)$')

class ParallelChecksInput(BaseModel):
    model_config = ConfigDict(extra='forbid')


def create_app(data_dir=None, start_workers=True):
    github_env_token = os.environ.pop('FACTORY_GITHUB_TOKEN', '')
    store = Store(Path(data_dir or ROOT / 'data'))

    @asynccontextmanager
    async def lifespan(_app):
        if start_workers:
            for task in store.list():
                if task.get('harness', {}).get('status') == 'running':
                    store.update(task['id'], harness={**task['harness'], 'status':'failed',
                                 'error':'Выполнение прервано перезапуском', 'finished_at':now()})
                if task['status'] in ('queued','generating','building','deploying'):
                    roles = task.get('swarm', [])
                    for role in roles:
                        if role['status'] == 'running':
                            role.update(status='failed', summary='Прервано перезапуском')
                    store.update(task['id'],status='failed',swarm=roles,error='Выполнение прервано перезапуском портала. Создайте задачу заново; существующие развёртывания сохранены.')
                check = task.get('kata_check')
                if check and check['status'] == 'running':
                    check['events'].append({'phase':'failed', 'time':now()})
                    check.update(status='failed', interrupted=True, error='Проверка в Kata прервана перезапуском портала.')
                    store.update(task['id'], kata_check=check)
                batch = task.get('parallel_checks')
                if batch and batch['status'] == 'running':
                    store.update(task['id'], parallel_checks=parallel_checks.finish_batch(batch, 'interrupted'))
        yield

    app = FastAPI(title='Software Factory', version='0.1.0', lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware,allowed_hosts=['127.0.0.1','localhost','[::1]'])
    app.state.store = store
    app.state.active = set()
    lock = threading.RLock()
    executor=ThreadPoolExecutor(max_workers=2,thread_name_prefix='factory')

    @app.middleware('http')
    async def protect_origin(request:Request, call_next):
        origin = request.headers.get('origin')
        if request.method not in ('GET','HEAD','OPTIONS') and origin is not None:
            if origin != f"{request.url.scheme}://{request.headers.get('host')}":
                return Response('Cross-origin mutation denied', status_code=403)
        return await call_next(request)

    def get(id):
        try: return store.get(id)
        except KeyError: raise HTTPException(404, 'Задача не найдена')

    def github(operation, *args):
        try:
            return operation(*args)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except repository.RepositoryNotFound as exc:
            raise HTTPException(404, str(exc)) from None
        except repository.RepositoryError as exc:
            raise HTTPException(502, str(exc)) from None

    def require_generation(profile):
        if not start_workers:
            return
        if not kata_runtime.configured():
            raise HTTPException(503, 'Среда Kata недоступна. Проверьте пул Agent Sandbox в мониторинге.')
        if profile.model_provider == 'openai' and not model.openai_configured():
            raise HTTPException(503, 'Подключите OpenAI API или выберите локальную модель.')
        if profile.model_provider == 'qwen4' and not model.qwen_role.available():
            raise HTTPException(503, 'Qwen4 или его профиль OpenHands недоступен. Проверьте мониторинг.')
        if profile.model_provider == 'codex' and not model.codex_available():
            raise HTTPException(503, 'Codex CLI не найден или не авторизован на сервере фабрики.')
        if profile.model_provider == 'ollama' and not model.local_available():
            raise HTTPException(503, 'Локальная модель недоступна. Проверьте подключение в разделе «Настройки».')

    def manual_step(id):
        """Count an operator action; the portal shows it next to the autopilot metrics."""
        store.update(id, manual_actions=store.get(id).get('manual_actions', 0) + 1)

    def launch(id, operation, *args):
        if not start_workers: return
        from factory.pipeline import Pipeline
        with lock:
            if id in app.state.active: raise HTTPException(409, 'Задача уже выполняется')
            app.state.active.add(id)
        def run():
            try:
                getattr(Pipeline(store),operation)(id,*args)
            except Exception as exc:
                store.log(id,'error',str(exc))
                task=store.get(id)
                surviving=any(d.get('status')=='running' for d in task.get('deployments',[]))
                if operation in ('deploy','build_and_deploy') and args:
                    errors=task.get('deployment_errors',{})
                    errors[args[0]]=str(exc)
                    store.update(id,deployment_errors=errors)
                stages=task.get('stages',[])
                for stage in stages:
                    if stage['status']=='running': stage['status']='failed'
                store.update(id,status='running' if surviving else 'failed',error=str(exc),stages=stages)
            finally:
                with lock: app.state.active.discard(id)
        executor.submit(run)

    @app.get('/api/status')
    def status():
        from factory.cluster import status
        return status()

    @app.get('/api/harness/status')
    def harness_status():
        from factory.release_harness import readiness
        return readiness()

    @app.get('/api/infrastructure')
    def infrastructure():
        from factory.cluster import kube, PROJECT
        import json
        projects = json.loads(kube('get','projectreleasebinding','-n','default','-o','json'))['items']
        environments = []
        titles={t.get('component'):t['title'] for t in store.list() if t.get('component')}
        for binding in projects:
            if binding['spec'].get('owner',{}).get('projectName') != PROJECT: continue
            ns=binding.get('status',{}).get('namespace')
            if not ns: continue
            pods=json.loads(kube('get','pods','-n',ns,'-o','json'))['items']
            environments.append({'name':binding['spec']['environment'],'namespace':ns,'workloads':[{'name':p['metadata']['name'],'component':p['metadata'].get('labels',{}).get('openchoreo.dev/component'),'display_name':titles.get(p['metadata'].get('labels',{}).get('openchoreo.dev/component'),p['metadata'].get('labels',{}).get('openchoreo.dev/component')),'phase':p.get('status',{}).get('phase'),'ready':all(c.get('ready') for c in p.get('status',{}).get('containerStatuses',[])) and bool(p.get('status',{}).get('containerStatuses')),'restarts':sum(c.get('restartCount',0) for c in p.get('status',{}).get('containerStatuses',[]))} for p in pods]})
        return {'environments':environments,'account':{'name':'Локальный администратор','workspace':'Software Factory','access':'RDP · локальная сессия'},'active_tasks':list(app.state.active)}

    @app.get('/api/repositories')
    def repositories():
        return github(repository.list_repositories)

    @app.get('/api/repositories/capabilities')
    def repository_capabilities():
        return {'branch_creation': bool(repository.github_token(github_env_token))}

    @app.get('/api/repositories/{name}/branches')
    def repository_branches(name: str):
        return github(repository.list_branches, name)

    @app.post('/api/repositories/{name}/branches', status_code=201)
    def create_repository_branch(name: str, body: BranchInput):
        token = repository.github_token(github_env_token)
        if not token:
            raise HTTPException(503, 'Создание веток в GitHub не настроено на сервере.')
        try:
            return repository.create_branch(name, body.source_branch, body.source_sha, body.name, token=token)
        except repository.BranchCreationError as exc:
            raise HTTPException(exc.status_code, str(exc)) from None
        except repository.RepositoryError:
            raise HTTPException(502, 'Не удалось получить ответ от GitHub. '
                                     'Обновите список веток перед повтором.') from None

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        if request.scope.get('endpoint') is create_repository_branch:
            return JSONResponse({'detail': 'Укажите исходную ветку, её SHA и имя новой ветки.'},
                                status_code=422)
        return await request_validation_exception_handler(request, exc)

    @app.get('/api/tasks')
    def tasks(): return store.list()

    @app.post('/api/tasks',status_code=201)
    def create(body:TaskInput):
        if body.start:
            require_generation(body)
        selection = None
        if body.repository is not None:
            github(repository.approve_repository, body.repository.name)
            selection = body.repository.model_dump()
        task = store.create(body.title, body.prompt, body.slug, body.model_provider,
                            execution_mode=body.execution_mode, database=body.database, autopilot=body.autopilot,
                            status='queued' if body.start else 'draft', repository_selection=selection, business_scenario=body.business_scenario)
        if body.start:
            launch(task['id'],'generate')
        return task

    @app.get('/api/tasks/{id}')
    def task(id:str): return get(id)

    @app.post('/api/tasks/{id}/start')
    def start_task(id: str, profile: TaskProfile):
        with lock, store.lock:
            task = get(id)
            if task['status'] != 'draft' or id in app.state.active:
                raise HTTPException(409, 'Задача уже запущена')
            if 'model_provider' not in profile.model_fields_set and task.get('model_provider'):
                profile = profile.model_copy(update={'model_provider': task['model_provider']})
        require_generation(profile)
        with lock, store.lock:
            if get(id)['status'] != 'draft' or id in app.state.active:
                raise HTTPException(409, 'Задача уже запущена')
            name = model.agent_model_name(profile.model_provider)
            task = store.update(id, **profile.model_dump(), status='queued', agent_runtime=kata_runtime.RUNTIME,
                                agent={'name':'Kata','model':name})
            launch(id, 'generate')
            return task

    @app.post('/api/tasks/{id}/harness', status_code=202)
    def release_harness(id: str, request: HarnessInput):
        from factory.release_harness import executable
        with lock, store.lock:
            task = get(id)
            last_run = task.get('harness', {})
            retry_check = (task.get('business_scenario') == MISSING_DOCUMENTS_SCENARIO
                           and task['status'] == 'failed' and bool(task.get('files'))
                           and last_run.get('status') == 'failed' and last_run.get('step') == 'kata'
                           and 'business_check' in last_run)
            if (id in app.state.active or task.get('harness', {}).get('status') == 'running'
                    or (task['status'] not in ('draft', 'review') and not retry_check)):
                raise HTTPException(409, 'Запуск доступен для черновика или задачи на ревью')
            if task['status'] == 'draft' and task.get('database') == 'postgres' and request.execution_mode != 'swarm':
                raise HTTPException(422, 'Для PostgreSQL выберите команду агентов')
            if start_workers and not os.access(executable(), os.X_OK):
                raise HTTPException(503, 'Исполнитель harness не установлен')
            generate = task['status'] == 'draft'
            if generate:
                profile = TaskProfile(model_provider='qwen4', execution_mode=request.execution_mode,
                                      database=task.get('database', 'ephemeral'))
                require_generation(profile)
                store.update(id, **profile.model_dump(), status='queued', agent_runtime=kata_runtime.RUNTIME,
                             agent={'name':'Kata','model':model.agent_model_name(profile.model_provider)})
            elif task.get('model_provider') not in ('qwen4', 'codex') and task.get('business_scenario') != MISSING_DOCUMENTS_SCENARIO:
                raise HTTPException(409, 'Для этого цикла требуется генерация Qwen4 или Codex')
            harness = {'status':'running', 'step':'generate', 'started_at':now()}
            if generate:
                harness['agent_backend'] = 'OpenHands / Qwen4'
            record = store.update(id, harness=harness, **({'status':'review','error':None} if retry_check else {}))
            launch(id, 'release_harness', generate)
            return record

    @app.post('/api/tasks/{id}/parallel-checks', status_code=410)
    def archived_parallel_checks(id: str, body: ParallelChecksInput):
        get(id)
        raise HTTPException(410, 'Проверки Substrate сохранены в истории. Создайте новую задачу для запуска в Kata.')

    @app.post('/api/tasks/{id}/approve')
    def approve(id:str):
        with lock, store.lock:
            task = get(id)
            if id in app.state.active: raise HTTPException(409,'Предыдущий этап ещё завершается; повторите через секунду')
            if task['status'] != 'review': raise HTTPException(409,'Сначала дождитесь кода для ревью')
            if task.get('business_scenario') == MISSING_DOCUMENTS_SCENARIO and task.get('files'):
                release_harness(id, HarnessInput())
                manual_step(id)
                store.log(id, 'review', 'Оператор запросил проверку расхождения в Kata перед выпуском в development.')
                return store.get(id)
            if not (kata_verified(task) or legacy_validation(task)):
                raise HTTPException(409, 'Для текущих исходников требуется успешная проверка в Kata.')
            manual_step(id)
            store.log(id,'review','Разрешение на сборку получено через API кабинета')
            store.update(id,status='building',approved_at=__import__('factory.store',fromlist=['now']).now())
            launch(id,'build_and_deploy','development')
        return store.get(id)

    @app.post('/api/tasks/{id}/autopilot')
    def autopilot(id:str):
        from factory.devops import gate_errors
        with lock, store.lock:
            task = get(id)
            if id in app.state.active: raise HTTPException(409,'Предыдущий этап ещё завершается; повторите через секунду')
            errors = gate_errors(task)
            if errors: raise HTTPException(409,'DevOps-агент не может начать: '+'; '.join(errors))
            manual_step(id)
            store.update(id, autopilot=True)
            store.log(id,'devops','Выпуск передан DevOps-агенту')
            launch(id,'autopilot')
        return store.get(id)

    @app.post('/api/tasks/{id}/retry')
    def retry_build(id:str):
        with lock, store.lock:
            task=get(id)
            if id in app.state.active:raise HTTPException(409,'Задача уже выполняется')
            if task['status']!='failed' or not task.get('approved_at') or not task.get('files'):
                raise HTTPException(409,'Повторная сборка доступна для одобренного кода после ошибки')
            if task.get('image'):raise HTTPException(409,'Готовый образ уже есть; повторите развёртывание в нужную среду')
            if not (kata_verified(task) or legacy_validation(task)):
                raise HTTPException(409, 'Для повторной сборки требуется проверка текущих исходников в Kata.')
            manual_step(id)
            store.log(id,'build','Повторная сборка одобренного кода без повторной генерации')
            store.update(id,status='building',error=None)
            launch(id,'build_and_deploy','development')
        return store.get(id)

    @app.post('/api/tasks/{id}/deploy')
    def deploy(id:str,body:DeployInput):
        with lock, store.lock:
            task = get(id)
            if id in app.state.active: raise HTTPException(409,'Предыдущий этап ещё завершается; повторите через секунду')
            if task['status'] not in ('running','failed') or not task.get('image') or not task.get('approved_at'): raise HTTPException(409,'Сначала одобрите и соберите приложение')
            if task.get('business_scenario') == MISSING_DOCUMENTS_SCENARIO and not kata_verified(task):
                raise HTTPException(409, 'Для выпуска требуется успешная бизнес-проверка текущих исходников в Kata')
            if (task.get('built_source_sha256') or task.get('agent_runtime') in ('e2b', kata_runtime.RUNTIME)
                    or task.get('execution_mode') == 'swarm'):
                prior = {'staging':'development', 'production':'staging'}.get(body.environment)
                latest_error = (task.get('deployment_errors') or {}).get(prior)
                verified = any(d['environment'] == prior and d['status'] == 'running' and d.get('tests_passed') is True
                               and d.get('image', task['image']) == task['image']
                               for d in task['deployments'])
                if prior and (latest_error or not verified):
                    raise HTTPException(409, 'Дождитесь успешной проверки в предыдущей среде')
            manual_step(id)
            store.update(id,status='deploying')
            launch(id,'deploy',body.environment)
        return store.get(id)

    @app.get('/api/tasks/{id}/runtime-logs')
    def runtime_logs(id:str,environment:str='development'):
        from factory.cluster import kube
        task=get(id)
        deployment=next((d for d in task['deployments'] if d['environment']==environment and d['status']=='running'),None)
        if not deployment:raise HTTPException(404,'Среда не развёрнута')
        output=kube('logs','-n',deployment['namespace'],'-l','openchoreo.dev/component='+task['component'],'--tail=100','--timestamps=true',timeout=15)
        return {'environment':environment,'logs':output.decode(errors='replace')[-32000:]}

    @app.get('/api/tasks/{id}/diff')
    def diff(id:str):
        task=get(id)
        if not task.get('repository'): raise HTTPException(409,'Изменения ещё не готовы')
        return {'diff':repository.task_diff(store.root/id, task['repository']), 'repository':task['repository']}

    @app.get('/api/tasks/{id}/changes.patch')
    def changes_patch(id: str):
        task = get(id)
        if not task.get('repository'):
            raise HTTPException(409, 'Изменения ещё не готовы')
        patch = repository.task_patch(store.root / id, task['repository'])
        return Response(patch, media_type='text/x-patch',
                        headers={'Content-Disposition': f'attachment; filename="{id}.patch"'})

    @app.get('/api/tasks/{id}/files')
    def files(id:str): return {'files':get(id)['files']}

    @app.get('/api/tasks/{id}/source.zip')
    def source(id:str):
        task = get(id)
        output = io.BytesIO()
        with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as z:
            for f in task['files']: z.writestr(f['path'],f['content'])
        return Response(output.getvalue(),media_type='application/zip',headers={'Content-Disposition':f'attachment; filename="{task["slug"]}.zip"'})

    @app.get('/apps/{id}/{environment}/{path:path}')
    def preview_redirect(id:str,environment:str,path:str,request:Request):
        from fastapi.responses import RedirectResponse
        task=get(id)
        if not any(d['environment']==environment and d['status']=='running' for d in task['deployments']):
            raise HTTPException(404,'Развёртывание не найдено')
        return RedirectResponse(f'http://{id}-{environment}.localhost:8788/'+path+('?' + request.url.query if request.url.query else ''))

    if (ROOT / 'static').exists():
        app.mount('/static',StaticFiles(directory=ROOT/'static'),name='static')
    @app.get('/')
    def index(): return FileResponse(ROOT/'static/index.html')
    return app

app = create_app()
