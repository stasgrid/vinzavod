"""Authenticated workbench HTTP interface."""
from contextlib import asynccontextmanager
import hashlib
import time
import html
from pathlib import Path

import httpx

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from .auth import authenticated, install_sessions
from .identity import install_identity
from .identity_store import IdentityStore
from .jobs import Jobs
from .rag import MAX_BYTES, Ollama, extract_document
from .serving import install_prediction
from .settings import Settings, get_settings
from .store import Store
from . import ml, content
from .telemetry import install_metrics
from . import contracts as api


class Query(BaseModel):
    model_config = ConfigDict(extra='forbid')
    question: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=4, ge=1, le=10)


class Training(BaseModel):
    model_config = ConfigDict(extra='forbid')
    seed: int = Field(default=42, ge=0, le=2**32 - 1)
    n_estimators: int = Field(default=50, ge=1, le=200)


def create_app(settings: Settings | None = None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.settings = settings or get_settings()
        app.root_path = app.state.settings.base_path
        app.state.store = Store(app.state.settings.database_url)
        app.state.store.open()
        if app.state.settings.auth_mode == 'oidc':
            app.state.identity = IdentityStore(app.state.store.pool)
        app.state.ollama = Ollama(app.state.settings)
        app.state.jobs = Jobs(app.state.settings, app.state.store)
        app.mount("/static", StaticFiles(directory=app.state.settings.static_dir, check_dir=False), name="static")
        try:
            yield
        finally:
            app.state.jobs.close()
            app.state.ollama.close()
            app.state.store.close()

    app = FastAPI(title='Local AI/ML Workbench', lifespan=lifespan, root_path=settings.base_path if settings else '')
    install_sessions(app)
    install_identity(app)
    install_prediction(app)
    install_metrics(app)

    @app.get('/health', response_model=api.StatusResponse)
    def health():
        return {'status': 'ok'}

    @app.get('/ready', response_model=api.StatusResponse, responses=api.error_responses(503))
    def ready(request: Request):
        try:
            request.app.state.store.ready()
        except Exception:
            raise HTTPException(503, 'Database is unavailable') from None
        return {'status': 'ready'}

    @app.get('/api/documents', dependencies=[Depends(authenticated)], response_model=api.DocumentsResponse, responses=api.error_responses(401, 403))
    def documents(request: Request):
        return {'documents': request.app.state.store.documents()}

    @app.post('/api/documents', dependencies=[Depends(authenticated)], response_model=api.Document, responses=api.error_responses(401, 403, 413, 415, 422, 503))
    def upload(request: Request, file: UploadFile = File(...)):
        data = file.file.read(MAX_BYTES + 1)
        text, filename, title, chunks = extract_document(data, file.filename or '')
        store = request.app.state.store
        existing = store.find_digest(hashlib.sha256(text.encode()).hexdigest())
        if existing:
            return existing
        embeddings = request.app.state.ollama.embeddings(chunks)
        result = store.save_document(text, filename, title, chunks, embeddings)
        request.app.state.business.labels('upload').inc()
        return result

    @app.delete('/api/documents/{identifier}', dependencies=[Depends(authenticated)], response_model=api.DeletedResponse, responses=api.error_responses(401, 403, 404))
    def delete_document(identifier: str, request: Request):
        if not request.app.state.store.delete_document(identifier):
            raise HTTPException(404, 'Document not found')
        return {'deleted': True}

    @app.post('/api/search', dependencies=[Depends(authenticated)], response_model=api.SearchResponse, responses=api.error_responses(401, 403, 422, 503))
    def search(body: Query, request: Request):
        if not body.question.strip():
            raise HTTPException(422, 'Question cannot be blank')
        vector = request.app.state.ollama.embeddings([body.question])[0]
        return {'sources': request.app.state.store.search(vector, body.top_k)}

    @app.post('/api/chat', dependencies=[Depends(authenticated)], response_model=api.ChatResponse, responses=api.error_responses(401, 403, 409, 422, 503))
    def chat(body: Query, request: Request):
        started = time.monotonic()
        if not request.app.state.store.documents():
            raise HTTPException(409, 'Upload a document before asking a question')
        sources = search(body, request)['sources']
        answer = request.app.state.ollama.chat(body.question, sources)
        request.app.state.business.labels('chat').inc()
        return {'answer': answer, 'sources': sources, 'model': request.app.state.settings.chat_model,
                'latency_ms': round((time.monotonic() - started) * 1000, 2)}

    @app.get('/api/experiments', dependencies=[Depends(authenticated)], response_model=api.ExperimentsResponse, responses=api.error_responses(401, 403, 503))
    def experiments(request: Request):
        try:
            return {'runs': ml.experiments(request.app.state.settings)}
        except Exception:
            raise HTTPException(503, 'MLflow tracking service is unavailable') from None

    @app.get('/api/models', dependencies=[Depends(authenticated)], response_model=api.ModelsResponse, responses=api.error_responses(401, 403, 503))
    def models(request: Request):
        try:
            return {'models': ml.models(request.app.state.settings)}
        except Exception:
            raise HTTPException(503, 'MLflow model registry is unavailable') from None

    @app.post('/api/train', status_code=202, dependencies=[Depends(authenticated)], response_model=api.TrainingAccepted, responses=api.error_responses(401, 403, 409, 422))
    def train(body: Training, request: Request):
        identifier = request.app.state.store.create_job(body.seed, body.n_estimators)
        if identifier is None:
            raise HTTPException(409, 'A training job is already active')
        request.app.state.jobs.submit(identifier, body.seed, body.n_estimators)
        request.app.state.business.labels('training_submitted').inc()
        return {'job_id': identifier, 'status': 'queued'}

    @app.get('/api/jobs/{identifier}', dependencies=[Depends(authenticated)], response_model=api.JobResponse, responses=api.error_responses(401, 403, 404))
    def job(identifier: str, request: Request):
        result = request.app.state.store.job(identifier)
        if not result:
            raise HTTPException(404, 'Training job not found')
        return result

    @app.get('/api/overview', dependencies=[Depends(authenticated)], response_model=api.OverviewResponse, responses=api.error_responses(401, 403))
    def overview(request: Request):
        documents = request.app.state.store.documents()
        services = {'database': 'ready', 'ollama': 'unavailable', 'mlflow': 'unavailable'}
        settings = request.app.state.settings
        try:
            response = request.app.state.ollama.client.get('/api/tags', timeout=3)
            response.raise_for_status()
            services['ollama'] = 'ready'
        except httpx.HTTPError:
            pass
        registered, runs = [], []
        try:
            registered, runs = ml.models(settings), ml.experiments(settings)
            services['mlflow'] = 'ready'
        except Exception:
            pass
        return {'documents': len(documents), 'chunks': sum(d['chunk_count'] for d in documents),
                'models': [{'name': name} for name in sorted({model['name'] for model in registered})],
                'runs': len(runs), 'services': services}

    @app.get('/api/guide', dependencies=[Depends(authenticated)], response_model=api.GuideResponse, responses=api.error_responses(401, 403))
    def guide(request: Request):
        return {'pages': content.guides(request.app.state.settings.guide_dir)}

    @app.get('/api/templates', dependencies=[Depends(authenticated)], response_model=api.TemplatesResponse, responses=api.error_responses(401, 403))
    def templates(request: Request):
        return {'templates': content.templates(request.app.state.settings.template_dir)}

    @app.get('/', response_class=HTMLResponse, include_in_schema=False)
    def index(request: Request):
        settings = request.app.state.settings
        path = Path(settings.static_dir) / 'index.html'
        if not path.is_file():
            raise HTTPException(503, 'Workbench UI assets are unavailable')
        document = path.read_text(encoding='utf-8')
        document = document.replace('<head>', '<head><base href="' + html.escape(settings.base_path + '/', quote=True) + '">', 1)
        return HTMLResponse(document, headers={'Content-Security-Policy': "default-src 'self'; base-uri 'self'; frame-ancestors 'none'"})

    return app


app = create_app()
