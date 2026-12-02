"""OIDC code + PKCE boundary; only verified claims become browser identities."""
import base64
import hashlib
import logging
import secrets
import time
from urllib.parse import unquote, urlencode, urlsplit

from cryptography.fernet import Fernet
from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
import httpx
import jwt

from .auth import COOKIE, config

BINDING_COOKIE = '__Host-forge_login'
PERMISSIONS = {'viewer': ['read', 'search', 'chat', 'predict'],
               'editor': ['read', 'search', 'chat', 'predict', 'upload', 'delete', 'train'],
               'admin': ['read', 'search', 'chat', 'predict', 'upload', 'delete', 'train', 'admin']}
AUDIT = logging.getLogger('workbench.identity')


def principal(identifier, email, name, role):
    return {'id': identifier, 'email': email, 'name': name, 'role': role, 'permissions': PERMISSIONS[role]}


def safe_return(value):
    decoded = unquote(value)
    if (not value.startswith('/') or decoded.startswith('//') or '\\' in decoded
            or any(ord(char) < 32 or ord(char) == 127 for char in decoded)):
        return '/'
    parts = urlsplit(value)
    return value if not parts.scheme and not parts.netloc else '/'


def require_oidc(settings):
    if settings.auth_mode != 'oidc':
        raise HTTPException(404, 'Account sign-in is not enabled')


def verify_token(token, jwks, transaction, settings):
    header = jwt.get_unverified_header(token)
    keys = [key for key in jwks['keys'] if key.get('kid') == header.get('kid')
            and key.get('kty') == 'RSA' and key.get('use', 'sig') == 'sig' and key.get('alg', 'RS256') == 'RS256']
    if header.get('alg') != 'RS256' or len(keys) != 1:
        raise jwt.InvalidTokenError('Invalid signing key')
    claims = jwt.decode(token, jwt.PyJWK(keys[0], algorithm='RS256').key, algorithms=['RS256'],
                        issuer=settings.oidc_issuer, audience=settings.oidc_client_id,
                        options={'require': ['iss', 'aud', 'sub', 'exp', 'iat', 'nonce']})
    if (not claims['sub'] or not isinstance(claims['nonce'], str)
            or not secrets.compare_digest(claims['nonce'], transaction['nonce'])
            or (isinstance(claims['aud'], list) and len(claims['aud']) > 1 and claims.get('azp') != settings.oidc_client_id)
            or ('azp' in claims and claims['azp'] != settings.oidc_client_id)):
        raise jwt.InvalidTokenError('Invalid identity claims')
    return claims


def install_identity(app):
    @app.get('/auth/login')
    def login(request: Request, return_to: str = '/', settings=Depends(config)):
        require_oidc(settings)
        state, nonce, verifier, binding = (secrets.token_urlsafe(32) for _ in range(4))
        request.app.state.identity.begin(state, binding, nonce, verifier, safe_return(return_to))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        query = urlencode({'client_id': settings.oidc_client_id, 'response_type': 'code', 'scope': 'openid profile email groups',
                           'redirect_uri': settings.public_url + '/auth/callback', 'state': state, 'nonce': nonce,
                           'code_challenge': challenge, 'code_challenge_method': 'S256'})
        response = RedirectResponse(settings.oidc_authorization_url + '?' + query, status_code=302)
        response.set_cookie(BINDING_COOKIE, binding, max_age=600, secure=True, httponly=True, samesite='lax', path='/')
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Referrer-Policy'] = 'no-referrer'
        return response

    @app.get('/auth/callback')
    def callback(request: Request, state: str = '', code: str = '', settings=Depends(config)):
        require_oidc(settings)
        binding = request.cookies.get(BINDING_COOKIE, '')
        transaction = request.app.state.identity.consume(state, binding) if state and binding else None
        if not transaction or not code or len(code) > 8192:
            AUDIT.info('identity outcome=denied reason=transaction')
            raise HTTPException(401, 'Invalid sign-in transaction')
        try:
            with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
                result = client.post(settings.oidc_token_url, data={
                    'grant_type': 'authorization_code', 'code': code, 'code_verifier': transaction['verifier'],
                    'redirect_uri': settings.public_url + '/auth/callback',
                    'client_id': settings.oidc_client_id, 'client_secret': settings.oidc_client_secret})
                result.raise_for_status()
                jwks = client.get(settings.oidc_jwks_url)
                jwks.raise_for_status()
                token = result.json()['id_token']
                claims = verify_token(token, jwks.json(), transaction, settings)
        except httpx.HTTPError:
            AUDIT.info('identity outcome=denied reason=provider')
            raise HTTPException(503, 'Identity provider is unavailable') from None
        except (jwt.PyJWTError, ValueError, KeyError, TypeError):
            AUDIT.info('identity outcome=denied reason=token')
            raise HTTPException(401, 'Invalid identity response') from None
        groups = claims.get('groups', [])
        if not isinstance(groups, list) or any(not isinstance(group, str) for group in groups):
            groups = []
        role = next((role for role in ('admin', 'editor', 'viewer')
                     if set(groups).intersection(getattr(settings, f'oidc_{role}_groups'))), None)
        if not role:
            AUDIT.info('identity outcome=denied reason=groups')
            raise HTTPException(403, 'Account has no platform role')
        username = str(claims.get('username', ''))
        name = claims.get('name') or ' '.join(str(claims.get(field, '')) for field in ('given_name', 'family_name')).strip() or username
        user = principal(claims['sub'], str(claims.get('email') or username), str(name), role)
        session = secrets.token_urlsafe(32)
        request.app.state.identity.create(session, user, Fernet(settings.session_encryption_key).encrypt(token.encode()).decode())
        response = RedirectResponse(transaction['return_to'], status_code=302)
        response.set_cookie(COOKIE, session, max_age=8 * 3600, secure=True, httponly=True, samesite='lax',
                            path=settings.base_path or '/', domain=settings.session_cookie_domain)
        response.delete_cookie(BINDING_COOKIE, path='/', secure=True, httponly=True, samesite='lax')
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Referrer-Policy'] = 'no-referrer'
        AUDIT.info('identity outcome=login role=%s', role)
        return response


    @app.get('/internal/auth/mlflow', status_code=204, responses={401: {}, 403: {}}, include_in_schema=False)
    def mlflow_auth(request: Request, settings=Depends(config)):
        require_oidc(settings)
        supplied = request.headers.get('x-edge-auth', '')
        if not supplied or not secrets.compare_digest(supplied.encode(), settings.edge_auth_token.encode()):
            raise HTTPException(401, 'Edge authentication required')
        row = request.app.state.identity.get(request.cookies.get(COOKIE, ''))
        if not row:
            raise HTTPException(401, 'Browser authentication required')
        user = row['principal']
        if user['role'] not in PERMISSIONS:
            raise HTTPException(403, 'Account has no platform role')
        now = int(time.time())
        assertion = jwt.encode({'iss': 'ai-forge-edge', 'aud': 'mlflow', 'sub': user['id'],
                                'email': user['email'], 'name': user['name'], 'role': user['role'],
                                'iat': now, 'exp': now + 60}, settings.mlflow_identity_key, algorithm='HS256')
        return Response(status_code=204, headers={'X-Forge-Identity': assertion, 'Cache-Control': 'no-store'})
