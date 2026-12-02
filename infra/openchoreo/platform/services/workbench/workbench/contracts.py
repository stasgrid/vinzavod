"""Public response contracts shared by the workbench and inference APIs."""
from http import HTTPStatus
from typing import Any, Literal

from pydantic import BaseModel, Field


class ErrorResponse(BaseModel):
    detail: str | list[dict[str, Any]]


def error_responses(*statuses):
    return {status: {'model': ErrorResponse, 'description': HTTPStatus(status).phrase} for status in statuses}


class StatusResponse(BaseModel):
    status: str


class SessionResponse(BaseModel):
    authenticated: bool


class AuthConfig(BaseModel):
    mode: Literal['token', 'oidc']
    login_url: str | None


class SessionUser(BaseModel):
    id: str
    email: str
    name: str
    role: Literal['admin', 'editor', 'viewer']
    permissions: list[str]


class CurrentSession(BaseModel):
    authenticated: Literal[True]
    user: SessionUser


class LogoutResponse(SessionResponse):
    logout_url: str | None = None


class Document(BaseModel):
    id: str
    title: str
    filename: str
    chunk_count: int
    created_at: str


class DocumentsResponse(BaseModel):
    documents: list[Document]


class DeletedResponse(BaseModel):
    deleted: Literal[True]


class Source(BaseModel):
    document_id: str
    title: str
    excerpt: str
    score: float


class SearchResponse(BaseModel):
    sources: list[Source]


class ChatResponse(SearchResponse):
    answer: str
    model: str
    latency_ms: float = Field(ge=0)


class ExperimentRun(BaseModel):
    run_id: str
    name: str
    status: str
    metrics: dict[str, float]
    params: dict[str, str]
    model_version: str | None
    created_at: str


class ExperimentsResponse(BaseModel):
    runs: list[ExperimentRun]


class RegisteredModel(BaseModel):
    name: str
    version: str
    run_id: str
    aliases: list[str]


class ModelsResponse(BaseModel):
    models: list[RegisteredModel]


class TrainingAccepted(BaseModel):
    job_id: str
    status: Literal['queued']


class JobResponse(BaseModel):
    job_id: str
    status: Literal['queued', 'running', 'succeeded', 'failed']
    run_id: str | None
    error: str | None


class PredictionResponse(BaseModel):
    prediction: Literal[0, 1, 2]
    label: Literal['setosa', 'versicolor', 'virginica']
    probabilities: list[float] = Field(min_length=3, max_length=3)
    model_version: str


class ModelName(BaseModel):
    name: str


class Services(BaseModel):
    database: str
    ollama: str
    mlflow: str


class OverviewResponse(BaseModel):
    documents: int
    chunks: int
    models: list[ModelName]
    runs: int
    services: Services


class GuidePage(BaseModel):
    slug: str
    title: str
    body: str


class GuideResponse(BaseModel):
    pages: list[GuidePage]


class TemplateFile(BaseModel):
    path: str
    content: str


class Template(BaseModel):
    name: str
    description: str
    files: list[TemplateFile]


class TemplatesResponse(BaseModel):
    templates: list[Template]
