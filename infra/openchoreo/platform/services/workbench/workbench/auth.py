"""CLI credentials and browser sessions share one explicit permission boundary."""
import hashlib
import secrets
from urllib.parse import urlencode, urlsplit

from fastapi import Depends, HTTPException, Request, Response, Security
from fastapi.security import APIKeyCookie, HTTPAuthorizationCredentials, HTTPBearer
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from pydantic import BaseModel, Field

from .contracts import AuthConfig, CurrentSession, LogoutResponse, SessionResponse, error_responses

COOKIE = 'workbench_session'
SESSION_SECONDS = 12 * 3600
BEARER = HTTPBearer(auto_error=False, scheme_name='BearerToken', description='Private automation credential')
SESSION = APIKeyCookie(name=COOKIE, auto_error=False, scheme_name='SessionCookie', description='HttpOnly browser session')


def config(request: Request):
    return request.app.state.settings


def serializer(settings):
    return URLSafeTimedSerializer(settings.session_secret, salt='workbench-session-v1')


def check_origin(request):
    settings = request.app.state.settings
    origin = request.headers.get('origin')
    if getattr(settings, 'auth_mode', 'token') == 'oidc':
        public = urlsplit(settings.public_url)
        expected = f'{public.scheme}://{public.netloc}'
        if not origin:
            raise HTTPException(403, 'Origin is required')
    else:
        expected = f'{request.url.scheme}://{request.url.netloc}'
    if request.headers.get('sec-fetch-site') == 'cross-site' or (origin and origin != expected):
        raise HTTPException(403, 'Cross-origin state changes are forbidden')


def enforce_permission(request, user):
    # Every future mutation defaults to admin until explicitly assigned a permission.
    if request.method not in ('GET', 'HEAD', 'OPTIONS'):
        path = request.scope.get('route').path
        permission = {('POST', '/api/search'): 'search', ('POST', '/api/chat'): 'chat',
                      ('POST', '/api/predict'): 'predict', ('POST', '/api/documents'): 'upload',
                      ('DELETE', '/api/documents/{identifier}'): 'delete', ('POST', '/api/train'): 'train',
                      ('DELETE', '/api/session'): 'read'}.get((request.method, path), 'admin')
        if permission not in user['permissions']:
            from .identity import AUDIT
            AUDIT.info('identity outcome=denied reason=permission role=%s', user['role'])
            raise HTTPException(403, 'Insufficient permissions')
    return user


def authenticated(request: Request, settings=Depends(config),
                  _bearer: HTTPAuthorizationCredentials | None = Security(BEARER),
                  _session: str | None = Security(SESSION)):
    from .identity import principal
    authorization = request.headers.get('authorization', '')
    if authorization:
        if authorization.startswith('Bearer '):
            token = authorization[7:].encode()
            if secrets.compare_digest(token, settings.platform_token.encode()):
                return enforce_permission(request, principal('operator', '', 'Automation operator', 'admin'))
            worker = getattr(settings, 'worker_read_token', '')
            if worker and secrets.compare_digest(token, worker.encode()):
                if request.scope.get('route').path == '/api/session' and request.method != 'GET':
                    raise HTTPException(403, 'Worker cannot change sessions')
                return enforce_permission(request, principal('worker', '', 'Read worker', 'viewer'))
        raise HTTPException(401, 'Invalid authentication')
    if getattr(settings, 'auth_mode', 'token') == 'oidc':
        row = request.app.state.identity.get(request.cookies.get(COOKIE, ''))
        if not row:
            raise HTTPException(401, 'Authentication required')
        user = row['principal']
    else:
        try:
            payload = serializer(settings).loads(request.cookies.get(COOKIE, ''), max_age=SESSION_SECONDS)
            if not isinstance(payload, str) or not secrets.compare_digest(payload, hashlib.sha256(settings.platform_token.encode()).hexdigest()):
                raise BadSignature('Invalid session')
        except (BadSignature, SignatureExpired):
            raise HTTPException(401, 'Authentication required') from None
        user = principal('legacy', '', 'Platform operator', 'admin')
    if request.method not in ('GET', 'HEAD', 'OPTIONS'):
        check_origin(request)
    return enforce_permission(request, user)


class Login(BaseModel):
    token: str = Field(max_length=1024)


def install_sessions(app):
    @app.get('/api/auth/config', response_model=AuthConfig)
    def auth_config(settings=Depends(config)):
        mode = getattr(settings, 'auth_mode', 'token')
        return {'mode': mode, 'login_url': settings.base_path + '/auth/login' if mode == 'oidc' else None}

    @app.get('/api/session', response_model=CurrentSession, responses=error_responses(401, 403))
    def current_session(response: Response, user=Depends(authenticated)):
        response.headers['Cache-Control'] = 'no-store'
        return {'authenticated': True, 'user': user}

    @app.post('/api/session', response_model=SessionResponse, responses=error_responses(401, 403, 410, 422))
    def login(body: Login, request: Request, response: Response, settings=Depends(config)):
        if getattr(settings, 'auth_mode', 'token') == 'oidc':
            raise HTTPException(410, 'Use account sign-in')
        check_origin(request)
        if not secrets.compare_digest(body.token.encode(), settings.platform_token.encode()):
            raise HTTPException(401, 'Invalid authentication')
        response.set_cookie(COOKIE, serializer(settings).dumps(hashlib.sha256(settings.platform_token.encode()).hexdigest()),
                            httponly=True, samesite='strict', secure=request.url.scheme == 'https',
                            path=settings.base_path or '/', max_age=SESSION_SECONDS)
        return {'authenticated': True}

    @app.delete('/api/session', dependencies=[Depends(authenticated)], response_model=LogoutResponse,
                response_model_exclude_none=True, responses=error_responses(401, 403))
    def logout(request: Request, response: Response, settings=Depends(config)):
        if getattr(settings, 'auth_mode', 'token') == 'oidc':
            from .identity import AUDIT
            request.app.state.identity.revoke(request.cookies.get(COOKIE, ''))
            response.delete_cookie(COOKIE, path=settings.base_path or '/', domain=settings.session_cookie_domain,
                                   secure=True, httponly=True, samesite='lax')
            response.headers['Cache-Control'] = 'no-store'
            AUDIT.info('identity outcome=logout')
            return {'authenticated': False, 'logout_url': settings.oidc_logout_url + '?' + urlencode({
                'client_id': settings.oidc_client_id, 'post_logout_redirect_uri': settings.public_url + '/'})}
        response.delete_cookie(COOKIE, path=settings.base_path or '/')
        return {'authenticated': False}
