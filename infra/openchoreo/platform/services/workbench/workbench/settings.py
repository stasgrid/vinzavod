"""Environment contracts; workflows need only MLflow, web processes need auth."""
from functools import lru_cache
from urllib.parse import urlparse
import re
from typing import Literal

from cryptography.fernet import Fernet

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def service_url(value):
    url = urlparse(value)
    if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password:
        raise ValueError('Service endpoints must be HTTP URLs without embedded credentials')
    return value.rstrip('/')


class MLSettings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra='ignore')
    mlflow_tracking_uri: str
    mlflow_tracking_username: str = Field(min_length=1)
    mlflow_tracking_password: str = Field(repr=False, min_length=1)
    _tracking_url = field_validator('mlflow_tracking_uri')(service_url)


class ServingSettings(MLSettings):
    platform_token: str = Field(repr=False, min_length=24)
    session_secret: str = Field(repr=False, min_length=24)
    base_path: str = ''

    @field_validator('base_path')
    @classmethod
    def valid_base_path(cls, value):
        value = value.rstrip('/')
        if not re.fullmatch(r'(?:/[A-Za-z0-9._~-]+)*', value) or '..' in value:
            raise ValueError('BASE_PATH must be an absolute URL prefix')
        return value


class Settings(ServingSettings):
    auth_mode: Literal['token', 'oidc'] = 'token'
    public_url: str = ''
    oidc_issuer: str = ''
    oidc_authorization_url: str = ''
    oidc_token_url: str = ''
    oidc_jwks_url: str = ''
    oidc_logout_url: str = ''
    oidc_client_id: str = ''
    oidc_client_secret: str = Field(default='', repr=False)
    oidc_admin_groups: list[str] = Field(default_factory=list)
    oidc_editor_groups: list[str] = Field(default_factory=list)
    oidc_viewer_groups: list[str] = Field(default_factory=list)
    session_encryption_key: str = Field(default='', repr=False)
    session_cookie_domain: str | None = None
    edge_auth_token: str = Field(default='', repr=False)
    mlflow_identity_key: str = Field(default='', repr=False)
    worker_read_token: str = Field(default='', repr=False)
    database_url: str = Field(repr=False)
    ollama_url: str
    chat_model: str = 'qwen3:0.6b'
    embed_model: str = 'qwen3-embedding:0.6b'
    embed_dim: int = 1024
    static_dir: str = '/app/services/workbench/static'
    guide_dir: str = '/app/content/guides'
    template_dir: str = '/app/content/templates'
    _ollama_url = field_validator('ollama_url')(service_url)

    @model_validator(mode='after')
    def identity_configuration(self):
        if self.auth_mode != 'oidc':
            return self
        for name in ('public_url', 'oidc_issuer', 'oidc_authorization_url', 'oidc_logout_url', 'oidc_token_url', 'oidc_jwks_url'):
            value = getattr(self, name)
            service_url(value)
            url = urlparse(value)
            back_channel = name in ('oidc_token_url', 'oidc_jwks_url')
            internal = url.hostname in ('localhost', '127.0.0.1', '::1') or url.hostname.endswith('.svc.cluster.local')
            if url.scheme != 'https' and not (back_channel and internal):
                raise ValueError(f'{name} requires HTTPS or an explicit internal back-channel')
            if url.query or url.fragment or any(ord(c) < 33 for c in value):
                raise ValueError(f'{name} cannot contain query, fragment or whitespace')
            if name == 'public_url' and url.path.rstrip('/') != self.base_path:
                raise ValueError('PUBLIC_URL path must match BASE_PATH')
        self.public_url = self.public_url.rstrip('/')
        if not self.oidc_client_id or not self.oidc_client_secret:
            raise ValueError('OIDC requires a confidential client')
        if not any((self.oidc_admin_groups, self.oidc_editor_groups, self.oidc_viewer_groups)):
            raise ValueError('OIDC requires explicit group allowlists')
        for name in ('edge_auth_token', 'mlflow_identity_key', 'worker_read_token'):
            if len(getattr(self, name)) < 32:
                raise ValueError(f'{name} requires at least 32 characters')
        credentials = [self.platform_token, self.worker_read_token, self.edge_auth_token, self.mlflow_identity_key]
        if len(set(credentials)) != len(credentials):
            raise ValueError('Identity and automation credentials must be distinct')
        Fernet(self.session_encryption_key.encode())
        if self.session_cookie_domain not in (None, 'platform.localhost'):
            raise ValueError('Session cookie domain must be platform.localhost or host-only')
        if self.session_cookie_domain and not (urlparse(self.public_url).hostname == self.session_cookie_domain
                or urlparse(self.public_url).hostname.endswith('.' + self.session_cookie_domain)):
            raise ValueError('Session cookie domain must contain the public host')
        return self

    @field_validator('embed_dim')
    @classmethod
    def embedding_dimension(cls, value):
        if value != 1024:
            raise ValueError('This platform requires 1024-dimensional embeddings')
        return value


@lru_cache
def get_settings():
    return Settings()


@lru_cache
def get_ml_settings():
    return MLSettings()


@lru_cache
def get_serving_settings():
    return ServingSettings()
