"""Narrow deployment entry point for the ML Lab inference Component."""
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .auth import authenticated, install_sessions
from .settings import ServingSettings, get_serving_settings
from . import ml
from .telemetry import install_metrics
from .numeric import FLOAT32_MAX
from .contracts import PredictionResponse, StatusResponse, error_responses


class Prediction(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    features: list[Annotated[float, Field(strict=True, ge=-FLOAT32_MAX, le=FLOAT32_MAX)]] = Field(min_length=4, max_length=4)
    version: str | None = Field(default=None, pattern=r'^[1-9][0-9]{0,9}$')


def install_prediction(app):
    @app.post('/api/predict', dependencies=[Depends(authenticated)], response_model=PredictionResponse, responses=error_responses(401, 403, 404, 409, 422, 503))
    def prediction(body: Prediction, request: Request):
        try:
            result = ml.predict(request.app.state.settings, body.features, body.version)
            if hasattr(request.app.state, 'business'):
                request.app.state.business.labels('prediction').inc()
            return result
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, 'MLflow registry or model artifacts are unavailable') from None


def create_app(settings: ServingSettings | None = None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.settings = settings or get_serving_settings()
        app.root_path = app.state.settings.base_path
        yield

    app = FastAPI(title='Iris inference', lifespan=lifespan, root_path=settings.base_path if settings else '')
    install_sessions(app)
    install_prediction(app)
    install_metrics(app)

    @app.get('/health', response_model=StatusResponse)
    def health():
        return {'status': 'ok'}

    @app.get('/ready', response_model=StatusResponse, responses=error_responses(503))
    def ready(request: Request):
        try:
            ml.models(request.app.state.settings)
        except Exception:
            raise HTTPException(503, 'Model registry is unavailable') from None
        return {'status': 'ready'}

    return app


app = create_app()
