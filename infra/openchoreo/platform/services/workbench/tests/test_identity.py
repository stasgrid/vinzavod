"""Identity acceptance through HTTPS HTTP clients and disposable PostgreSQL."""
import base64
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import jwt
import psycopg
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def provider():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    state = {'key': key, 'claims': {}, 'groups': ['team-viewers'], 'unavailable': False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
            self.wfile.write(json.dumps({'keys': [dict(jwk, kid='test-key', alg='RS256', use='sig')]}).encode())

        def do_POST(self):
            if state['unavailable']:
                self.send_error(503)
                return
            data = parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode())
            digest = base64.urlsafe_b64encode(hashlib.sha256(data['code_verifier'][0].encode()).digest()).rstrip(b'=').decode()
            if (digest != state['challenge'] or data['grant_type'] != ['authorization_code']
                    or data['client_id'] != ['forge-test'] or data['client_secret'] != ['oidc-test-secret']
                    or data['redirect_uri'] != ['https://platform.localhost:18443/auth/callback']):
                self.send_error(400)
                return
            claims = {'iss': 'https://id.platform.localhost:18443', 'aud': 'forge-test',
                      'sub': 'user-123', 'email': 'viewer@example.test', 'name': 'Test Person',
                      'nonce': state['nonce'], 'iat': int(time.time()), 'exp': int(time.time()) + 300,
                      'groups': state['groups'], **state['claims']}
            for missing in state.get('missing', []):
                claims.pop(missing, None)
            token = jwt.encode(claims, state['key'], algorithm='RS256', headers={'kid': 'test-key'})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({'id_token': token, 'access_token': 'never-stored-test-access-token', 'token_type': 'Bearer'}).encode())

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state['url'] = f'http://127.0.0.1:{server.server_port}'
    yield state
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def oidc_settings(settings, provider):
    return settings.model_copy(update={
        'auth_mode': 'oidc', 'public_url': 'https://platform.localhost:18443',
        'oidc_issuer': 'https://id.platform.localhost:18443',
        'oidc_authorization_url': 'https://id.platform.localhost:18443/authorize',
        'oidc_token_url': provider['url'] + '/token', 'oidc_jwks_url': provider['url'] + '/jwks',
        'oidc_logout_url': 'https://id.platform.localhost:18443/logout',
        'oidc_client_id': 'forge-test', 'oidc_client_secret': 'oidc-test-secret',
        'oidc_admin_groups': ['team-admins'], 'oidc_editor_groups': ['team-editors'],
        'oidc_viewer_groups': ['team-viewers'], 'session_encryption_key': Fernet.generate_key().decode(),
        'session_cookie_domain': None, 'edge_auth_token': 'edge-secret-test-only-32-characters',
        'mlflow_identity_key': 'mlflow-identity-test-key-32-characters',
        'worker_read_token': 'worker-test-token-32-characters-only',
    })


@pytest.fixture
def oidc_client(oidc_settings):
    from workbench.app import create_app
    with TestClient(create_app(oidc_settings), base_url='https://platform.localhost:18443') as client:
        yield client


def test_oidc_requires_account_sign_in(oidc_client):
    response = oidc_client.get('/api/auth/config')
    assert response.status_code == 200
    assert response.json() == {'mode': 'oidc', 'login_url': '/auth/login'}
    assert oidc_client.post('/api/session', json={'token': 'test-platform-token-not-production'}).status_code in (401, 403, 410)
    assert oidc_client.get('/api/session').status_code == 401


def begin(client, provider, return_to='/'):
    response = client.get('/auth/login', params={'return_to': return_to}, follow_redirects=False)
    assert response.status_code == 302
    query = parse_qs(urlsplit(response.headers['location']).query)
    assert query['code_challenge_method'] == ['S256']
    assert query['response_type'] == ['code']
    provider['nonce'] = query['nonce'][0]
    provider['challenge'] = query['code_challenge'][0]
    return {'state': query['state'][0], 'code': 'test-authorization-code'}


def sign_in(client, provider, return_to='/'):
    return client.get('/auth/callback', params=begin(client, provider, return_to), follow_redirects=False)


def test_signed_callback_creates_opaque_secure_session(oidc_client, provider, oidc_settings):
    response = sign_in(oidc_client, provider, '/?welcome=1')
    assert response.status_code == 302
    assert response.headers['location'] == '/?welcome=1'
    cookie = response.headers['set-cookie']
    assert 'Secure' in cookie and 'HttpOnly' in cookie and 'SameSite=lax' in cookie
    session = oidc_client.get('/api/session')
    assert session.status_code == 200
    assert session.json()['user'] == {'id': 'user-123', 'email': 'viewer@example.test', 'name': 'Test Person',
                                      'role': 'viewer', 'permissions': ['read', 'search', 'chat', 'predict']}
    opaque = oidc_client.cookies.get('workbench_session')
    assert len(opaque) >= 40 and '.' not in opaque
    with psycopg.connect(oidc_settings.database_url) as conn:
        row = conn.execute('SELECT identifier, logout_token FROM identity_sessions').fetchone()
    assert row[0] == hashlib.sha256(opaque.encode()).hexdigest()
    assert 'eyJ' not in row[1]
    assert Fernet(oidc_settings.session_encryption_key).decrypt(row[1].encode()).decode().startswith('eyJ')


@pytest.mark.parametrize('claims,missing', [
    ({'iss': 'https://attacker.test'}, []), ({'aud': 'other-client'}, []),
    ({'nonce': 'other-nonce'}, []), ({'exp': 1}, []), ({'sub': ''}, []), ({}, ['sub']),
    ({}, ['exp']), ({}, ['nonce']), ({'aud': ['forge-test', 'other'], 'azp': 'other'}, []),
])
def test_invalid_signed_claims_rejected(oidc_client, provider, claims, missing):
    params = begin(oidc_client, provider)
    provider['claims'] = claims
    provider['missing'] = missing
    response = oidc_client.get('/auth/callback', params=params)
    assert response.status_code == 401
    assert oidc_client.get('/api/session').status_code == 401


def test_forged_signature_rejected(oidc_client, provider):
    params = begin(oidc_client, provider)
    provider['key'] = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert oidc_client.get('/auth/callback', params=params).status_code == 401


def test_callback_state_binding_and_replay(oidc_client, provider, oidc_settings):
    from workbench.app import create_app
    params = begin(oidc_client, provider)
    with TestClient(create_app(oidc_settings), base_url='https://platform.localhost:18443') as stranger:
        assert stranger.get('/auth/callback', params=params).status_code == 401
    assert oidc_client.get('/auth/callback', params=params, follow_redirects=False).status_code == 302
    assert oidc_client.get('/auth/callback', params=params, follow_redirects=False).status_code == 401


def test_expired_transaction_rejected(oidc_client, provider, oidc_settings):
    params = begin(oidc_client, provider)
    with psycopg.connect(oidc_settings.database_url) as conn:
        conn.execute("UPDATE identity_transactions SET expires_at = now() - interval '1 second'")
    assert oidc_client.get('/auth/callback', params=params).status_code == 401


@pytest.mark.parametrize('return_to', ['https://attacker.test', '//attacker.test', '/\\attacker.test', '/%5cattacker.test', '/%2fattacker.test', '/\nattacker.test'])
def test_return_path_cannot_leave_origin(oidc_client, provider, return_to):
    response = sign_in(oidc_client, provider, return_to)
    assert response.status_code == 302
    assert response.headers['location'] == '/'


def test_unknown_groups_denied(oidc_client, provider):
    provider['groups'] = ['unlisted']
    assert sign_in(oidc_client, provider).status_code == 403
    assert oidc_client.get('/api/session').status_code == 401


def test_provider_outage_consumes_transaction_without_session(oidc_client, provider):
    params = begin(oidc_client, provider)
    provider['unavailable'] = True
    assert oidc_client.get('/auth/callback', params=params).status_code == 503
    provider['unavailable'] = False
    assert oidc_client.get('/auth/callback', params=params).status_code == 401
    assert oidc_client.get('/api/session').status_code == 401


def test_cookie_csrf_uses_canonical_origin(oidc_client, provider):
    assert sign_in(oidc_client, provider).status_code == 302
    for headers in ({}, {'Origin': 'https://attacker.test'},
                    {'Origin': 'https://attacker.test', 'Host': 'attacker.test'},
                    {'Origin': 'https://platform.localhost:18443', 'Sec-Fetch-Site': 'cross-site'}):
        assert oidc_client.post('/api/search', json={'question': 'Python'}, headers=headers).status_code == 403
    assert oidc_client.post('/api/search', json={'question': 'Python'},
                           headers={'Origin': 'https://platform.localhost:18443'}).status_code == 200


@pytest.mark.parametrize('group,role', [('team-viewers', 'viewer'), ('team-editors', 'editor'), ('team-admins', 'admin')])
def test_role_permissions_through_http(oidc_client, provider, group, role):
    provider['groups'] = [group]
    assert sign_in(oidc_client, provider).status_code == 302
    assert oidc_client.get('/api/session').json()['user']['role'] == role
    headers = {'Origin': 'https://platform.localhost:18443'}
    uploaded = oidc_client.post('/api/documents', files={'file': ('readme.txt', b'Python is a programming language.')}, headers=headers)
    assert uploaded.status_code == (403 if role == 'viewer' else 200)
    deleted = oidc_client.delete('/api/documents/00000000-0000-0000-0000-000000000001', headers=headers)
    assert deleted.status_code == (403 if role == 'viewer' else 404)
    if role == 'viewer':
        assert oidc_client.post('/api/train', json={}, headers=headers).status_code == 403


def test_worker_is_read_only_operator_is_admin(oidc_client, oidc_settings):
    oidc_client.headers['Authorization'] = 'Bearer ' + oidc_settings.worker_read_token
    assert oidc_client.get('/api/session').json()['user']['role'] == 'viewer'
    assert oidc_client.get('/api/documents').status_code == 200
    assert oidc_client.post('/api/search', json={'question': 'Python'}).status_code == 200
    assert oidc_client.post('/api/documents', files={'file': ('a.txt', b'Python')}).status_code == 403
    assert oidc_client.post('/api/train', json={}).status_code == 403
    assert oidc_client.delete('/api/documents/00000000-0000-0000-0000-000000000001').status_code == 403
    assert oidc_client.post('/api/session', json={'token': oidc_settings.worker_read_token}).status_code == 410
    oidc_client.headers['Authorization'] = 'Bearer ' + oidc_settings.platform_token
    assert oidc_client.get('/api/session').json()['user']['role'] == 'admin'
    assert oidc_client.post('/api/documents', files={'file': ('a.txt', b'Python')}).status_code == 200


def test_session_survives_process_restart_and_logout_revokes(oidc_client, oidc_settings, provider):
    from workbench.app import create_app
    assert sign_in(oidc_client, provider).status_code == 302
    cookie = oidc_client.cookies.get('workbench_session')
    with TestClient(create_app(oidc_settings), base_url=oidc_settings.public_url) as restarted:
        restarted.cookies.set('workbench_session', cookie)
        assert restarted.get('/api/session').status_code == 200
        response = restarted.delete('/api/session', headers={'Origin': oidc_settings.public_url})
        assert response.status_code == 200
        assert response.json()['authenticated'] is False
        logout = urlsplit(response.json()['logout_url'])
        assert logout.scheme + '://' + logout.netloc + logout.path == oidc_settings.oidc_logout_url
        assert parse_qs(logout.query)['post_logout_redirect_uri'] == [oidc_settings.public_url + '/']
    assert oidc_client.get('/api/session').status_code == 401


@pytest.mark.parametrize('column,age', [('expires_at', '1 second'), ('last_seen', '31 minutes')])
def test_session_absolute_and_idle_expiry(oidc_client, oidc_settings, provider, column, age):
    assert sign_in(oidc_client, provider).status_code == 302
    with psycopg.connect(oidc_settings.database_url) as conn:
        conn.execute(f"UPDATE identity_sessions SET {column}=now()-interval '{age}'")
    assert oidc_client.get('/api/session').status_code == 401


def test_edge_assertion_requires_secret_and_browser(oidc_client, oidc_settings, provider):
    edge = {'X-Edge-Auth': oidc_settings.edge_auth_token}
    assert oidc_client.get('/internal/auth/mlflow', headers=edge).status_code == 401
    oidc_client.headers['Authorization'] = 'Bearer ' + oidc_settings.platform_token
    assert oidc_client.get('/internal/auth/mlflow', headers=edge).status_code == 401
    del oidc_client.headers['Authorization']
    assert sign_in(oidc_client, provider).status_code == 302
    assert oidc_client.get('/internal/auth/mlflow').status_code == 401
    response = oidc_client.get('/internal/auth/mlflow', headers={**edge, 'X-Forge-Identity': 'forged'})
    assert response.status_code == 204
    claims = jwt.decode(response.headers['X-Forge-Identity'], oidc_settings.mlflow_identity_key,
                        algorithms=['HS256'], audience='mlflow', issuer='ai-forge-edge')
    assert claims['sub'] == 'user-123' and claims['role'] == 'viewer'
    assert 0 < claims['exp'] - claims['iat'] <= 60
    oidc_client.delete('/api/session', headers={'Origin': oidc_settings.public_url})
    assert oidc_client.get('/internal/auth/mlflow', headers=edge).status_code == 401


@pytest.mark.parametrize('field,value', [
    ('auth_mode', 'typo'), ('public_url', 'http://platform.localhost'),
    ('oidc_issuer', 'http://id.platform.localhost'), ('oidc_authorization_url', 'http://id.platform.localhost/auth'),
    ('oidc_logout_url', 'https://user:pass@id.platform.localhost/logout'),
    ('oidc_token_url', 'http://public.example.test/token'), ('oidc_jwks_url', 'http://evil.test/jwks'),
    ('session_cookie_domain', 'attacker.test'), ('session_encryption_key', 'weak'),
    ('mlflow_identity_key', 'weak'), ('edge_auth_token', 'weak'), ('worker_read_token', 'weak'),
])
def test_oidc_settings_reject_unsafe_config(oidc_settings, field, value):
    from pydantic import ValidationError
    from workbench.settings import Settings
    with pytest.raises(ValidationError):
        Settings(**{**oidc_settings.model_dump(), field: value})


def test_oidc_config_allows_explicit_cluster_back_channel(oidc_settings):
    from workbench.settings import Settings
    values = oidc_settings.model_dump()
    values.update(oidc_token_url='http://thunder-service.thunder.svc.cluster.local:8090/token',
                  oidc_jwks_url='http://thunder-service.thunder.svc.cluster.local:8090/jwks',
                  session_cookie_domain='platform.localhost')
    checked = Settings(**values)
    assert checked.oidc_issuer == 'https://id.platform.localhost:18443'
    for secret in ('oidc_client_secret', 'session_encryption_key', 'edge_auth_token', 'mlflow_identity_key', 'worker_read_token'):
        assert getattr(checked, secret) not in repr(checked)


def test_new_login_revokes_previous_role_sessions(oidc_client, provider, oidc_settings):
    from workbench.app import create_app
    provider['groups'] = ['team-admins']
    assert sign_in(oidc_client, provider).status_code == 302
    previous = oidc_client.cookies.get('workbench_session')
    provider['groups'] = ['team-viewers']
    assert sign_in(oidc_client, provider).status_code == 302
    assert oidc_client.get('/api/session').json()['user']['role'] == 'viewer'
    with TestClient(create_app(oidc_settings), base_url=oidc_settings.public_url) as old_browser:
        old_browser.cookies.set('workbench_session', previous)
        assert old_browser.get('/api/session').status_code == 401


def test_worker_cannot_revoke_browser_session(oidc_client, provider, oidc_settings):
    assert sign_in(oidc_client, provider).status_code == 302
    response = oidc_client.delete('/api/session', headers={'Authorization': 'Bearer ' + oidc_settings.worker_read_token})
    assert response.status_code == 403
    assert oidc_client.get('/api/session').status_code == 200


def test_signed_username_and_profile_supply_display_fallback(oidc_client, provider):
    provider['missing'] = ['email', 'name']
    provider['claims'] = {'username': 'account@example.test', 'given_name': 'Test', 'family_name': 'Account'}
    assert sign_in(oidc_client, provider).status_code == 302
    user = oidc_client.get('/api/session').json()['user']
    assert user['email'] == 'account@example.test'
    assert user['name'] == 'Test Account'
