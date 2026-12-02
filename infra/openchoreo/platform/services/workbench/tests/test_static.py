"""Public assets resolve at both supported mounts; content stays authenticated."""
import base64
import hashlib
import json
import socket
import threading
import time
from contextlib import contextmanager
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlsplit

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[3]


class Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.base = None
        self.urls = []

    def handle_starttag(self, tag, attributes):
        attributes = dict(attributes)
        if tag == 'base':
            self.base = attributes['href']
        if tag == 'script':
            self.urls.append(attributes['src'])
        if tag == 'link' and attributes.get('rel') == 'stylesheet':
            self.urls.append(attributes['href'])


@pytest.mark.parametrize('prefix', ['', '/workbench-http'])
def test_public_ui_resolves_assets_and_protects_content(settings, prefix):
    from workbench.app import create_app
    settings = settings.model_copy(update={
        'base_path': prefix,
        'static_dir': str(ROOT / 'services/workbench/static'),
        'guide_dir': str(ROOT / 'content/guides'),
        'template_dir': str(ROOT / 'content/templates'),
    })
    with TestClient(create_app(settings)) as client:
        response = client.get(prefix + '/')
        assert response.status_code == 200
        assert 'AI Forge' in response.text
        assert 'frame-ancestors' in response.headers['content-security-policy']
        assets = Assets()
        assets.feed(response.text)
        assert assets.base == prefix + '/'
        assert len(assets.urls) == 2
        for asset in assets.urls:
            assert not urlparse(asset).netloc
            response = client.get(urljoin(assets.base, asset))
            assert response.status_code == 200
        assert client.get(prefix + '/static/missing.js').status_code == 404
        assert client.get(prefix + '/api/guide').status_code == 401
        assert client.get(prefix + '/api/templates').status_code == 401
        response = client.post(prefix + '/api/session', json={'token': settings.platform_token})
        assert response.status_code == 200
        pages = client.get(prefix + '/api/guide').json()['pages']
        assert 8 <= len(pages) <= 10
        assert all(page['body'].startswith('# ') for page in pages)
        templates = client.get(prefix + '/api/templates').json()['templates']
        assert len(templates) == 3
        for template in templates:
            names = {file['path'] for file in template['files']}
            assert {'Dockerfile', 'README.md', 'requirements.txt'} <= names
            assert 'manifest.json' not in names
        assert client.delete(prefix + '/api/session').status_code == 200
        assert client.get(prefix + '/api/guide').status_code == 401


@pytest.mark.parametrize('mode', ['token', 'oidc'])
@pytest.mark.parametrize('prefix', ['', '/workbench-http'])
def test_public_sign_in_offers_account_and_legacy_modes(settings, mode, prefix):
    """The public shell must let config select an account flow before authentication."""
    from workbench.app import create_app
    settings = settings.model_copy(update={
        'auth_mode': mode, 'base_path': prefix,
        'static_dir': str(ROOT / 'services/workbench/static'),
    })
    with TestClient(create_app(settings)) as client:
        shell = client.get(prefix + '/')
        assert shell.status_code == 200
        assert 'id="account-login"' in shell.text
        assert 'id="legacy-login"' in shell.text
        assert 'id="account-identity"' in shell.text
        assert 'data-permission="upload"' in shell.text
        assert 'data-permission="train"' in shell.text
        assert client.get(prefix + '/static/app.js').status_code == 200
        assert client.get(prefix + '/api/auth/config').json() == {
            'mode': mode, 'login_url': prefix + '/auth/login' if mode == 'oidc' else None,
        }
        assert client.get(prefix + '/api/session').status_code == 401


# Browser coverage is opt-in when Playwright is installed. It runs the actual app
# over disposable loopback HTTP, PostgreSQL and a signed external test IdP. This
# deliberately does not claim TLS or native multi-app SSO acceptance.
@contextmanager
def ui_http_server(app):
    import uvicorn
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    url = f'http://localhost:{sock.getsockname()[1]}'
    server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            if not thread.is_alive():
                pytest.fail('Disposable UI HTTP server stopped')
            time.sleep(.05)
        else:
            pytest.fail('Disposable UI HTTP server did not start')
        yield url
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
        assert not thread.is_alive()


@pytest.fixture
def browser():
    playwright = pytest.importorskip('playwright.sync_api', reason='Install Playwright for controlled UI acceptance')
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def browser_provider():
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    state = {'groups': ['team-viewers'], 'codes': {}, 'sign_ins': 0, 'logouts': 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, body):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_GET(self):
            parts = urlsplit(self.path)
            query = parse_qs(parts.query)
            if parts.path == '/authorize':
                # The external test provider replaces only the human password step.
                import secrets
                code = secrets.token_urlsafe(24)
                state['codes'][code] = query
                state['sign_ins'] += 1
                self.send_response(302)
                self.send_header('Location', query['redirect_uri'][0] + '?' + urlencode({
                    'code': code, 'state': query['state'][0],
                }))
                self.end_headers()
            elif parts.path == '/jwks':
                jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
                self.respond({'keys': [dict(jwk, kid='ui-key', alg='RS256', use='sig')]})
            elif parts.path == '/logout':
                assert query['client_id'] == ['forge-ui-test']
                assert query['post_logout_redirect_uri'] == [state['public_url'] + '/']
                state['logouts'] += 1
                self.send_response(302)
                self.send_header('Location', query['post_logout_redirect_uri'][0])
                self.end_headers()
            else:
                self.send_error(404)

        def do_POST(self):
            body = parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode())
            authorization = state['codes'].pop(body['code'][0])
            challenge = base64.urlsafe_b64encode(hashlib.sha256(body['code_verifier'][0].encode()).digest()).rstrip(b'=').decode()
            assert challenge == authorization['code_challenge'][0]
            assert body['redirect_uri'] == [state['public_url'] + '/auth/callback']
            assert body['client_secret'] == ['test-only-client-secret']
            self.respond({'id_token': jwt.encode({
                'iss': state['url'], 'aud': 'forge-ui-test', 'sub': 'ui-person',
                'name': '<img src=x onerror=alert(1)>', 'email': 'person@example.test',
                'nonce': authorization['nonce'][0], 'groups': state['groups'],
                'iat': int(time.time()), 'exp': int(time.time()) + 300,
            }, key, algorithm='RS256', headers={'kid': 'ui-key'})})

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    state['url'] = f'http://localhost:{server.server_port}'
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def ui_assets(settings, tmp_path):
    import shutil
    static = tmp_path / 'public'
    shutil.copytree(ROOT / 'services/workbench/static', static)
    (static / 'platform.json').write_text(json.dumps({
        'console_url': 'https://console.platform.localhost:18443',
        'mlflow_url': 'https://mlflow.platform.localhost:18443',
        'source_path': '<img src=x onerror=alert(1)>',
        'developer_api_url': 'javascript:alert(1)',
    }))
    return settings.model_copy(update={
        'static_dir': str(static), 'guide_dir': str(ROOT / 'content/guides'),
        'template_dir': str(ROOT / 'content/templates'),
    })


def assert_private_browser_state(page):
    assert page.evaluate('Object.keys(localStorage)') == []
    assert page.evaluate('Object.keys(sessionStorage)') == []
    assert 'workbench_session' not in page.evaluate('document.cookie')


def test_browser_legacy_sign_in_restore_logout(browser, settings, tmp_path):
    from workbench.app import create_app
    from playwright.sync_api import expect
    settings = ui_assets(settings, tmp_path)
    with ui_http_server(create_app(settings)) as url:
        context = browser.new_context()
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            page.goto(url)
            expect(page.locator('#legacy-login')).to_be_visible()
            expect(page.locator('#account-login')).to_be_hidden()
            page.locator('#token').fill(settings.platform_token)
            page.locator('#login-form button').click()
            expect(page.locator('#application')).to_be_visible()
            expect(page.locator('#account-identity')).to_contain_text('admin')
            assert page.locator('#token').input_value() == ''
            page.reload()
            expect(page.locator('#application')).to_be_visible()
            assert_private_browser_state(page)
            page.locator('#logout').click()
            expect(page.locator('#login-view')).to_be_visible()
            assert page.request.get(url + '/api/session').status == 401
            assert errors == []
        finally:
            context.close()


def exercise_editor_training_after_terminal_job(page, url, terminal):
    """Observe public job HTTP transitions and submit changed parameters twice."""
    from playwright.sync_api import expect
    submissions = []
    polls = {}

    def submit(route):
        assert route.request.method == 'POST'
        submissions.append(route.request.post_data_json)
        job_id = f'controlled-job-{len(submissions)}'
        polls[job_id] = 0
        route.fulfill(status=202, json={'job_id': job_id, 'status': 'queued'})

    def job_status(route):
        job_id = urlsplit(route.request.url).path.rsplit('/', 1)[1]
        polls[job_id] += 1
        state = 'running' if polls[job_id] == 1 else terminal
        route.fulfill(json={
            'job_id': job_id, 'status': state,
            'run_id': f'controlled-run-{job_id}' if state == 'succeeded' else None,
            'error': 'Controlled training failure' if state == 'failed' else None,
        })

    page.route(url + '/api/train', submit)
    page.route(url + '/api/jobs/*', job_status)
    try:
        for seed, estimators in [(42, 50), (7, 100)]:
            expect(page.locator('#seed')).to_be_enabled()
            expect(page.locator('#estimators')).to_be_enabled()
            page.locator('#seed').fill(str(seed))
            page.locator('#estimators').fill(str(estimators))
            page.locator('#train-form button').click()
            expect(page.locator('#training-status')).to_contain_text('Выполняется')
            expect(page.locator('#seed')).to_be_disabled()
            expect(page.locator('#estimators')).to_be_disabled()
            expect(page.locator('#train-form button')).to_be_disabled()
            expect(page.locator('#training-status')).to_contain_text(
                'Завершено' if terminal == 'succeeded' else 'Controlled training failure')
            expect(page.locator('#seed')).to_be_enabled()
            expect(page.locator('#estimators')).to_be_enabled()
            expect(page.locator('#train-form button')).to_be_enabled()
        assert submissions == [
            {'seed': 42, 'n_estimators': 50}, {'seed': 7, 'n_estimators': 100},
        ]
    finally:
        page.unroute(url + '/api/train', submit)
        page.unroute(url + '/api/jobs/*', job_status)


@pytest.mark.parametrize('role,width,prefix,terminal', [
    ('viewer', 390, '/workbench-http', None),
    ('editor', 1440, '', 'succeeded'),
    ('editor', 1440, '', 'failed'),
])
def test_browser_account_session_roles_rag_and_logout(browser, browser_provider, settings, tmp_path, role, width, prefix, terminal):
    from cryptography.fernet import Fernet
    from workbench.app import create_app
    from playwright.sync_api import expect
    import httpx
    settings = ui_assets(settings, tmp_path).model_copy(update={
        'auth_mode': 'oidc', 'base_path': prefix, 'oidc_issuer': browser_provider['url'],
        'oidc_authorization_url': browser_provider['url'] + '/authorize',
        'oidc_token_url': browser_provider['url'] + '/token',
        'oidc_jwks_url': browser_provider['url'] + '/jwks',
        'oidc_logout_url': browser_provider['url'] + '/logout',
        'oidc_client_id': 'forge-ui-test', 'oidc_client_secret': 'test-only-client-secret',
        'oidc_viewer_groups': ['team-viewers'], 'oidc_editor_groups': ['team-editors'],
        'session_encryption_key': Fernet.generate_key().decode(),
    })
    browser_provider['groups'] = ['team-viewers' if role == 'viewer' else 'team-editors']
    # Model-copy allows the test-only HTTP localhost origin. Production settings
    # validate HTTPS, which the coordinator tests against the trusted TLS edge.
    with ui_http_server(create_app(settings)) as origin:
        url = origin + prefix
        settings.public_url = url
        browser_provider['public_url'] = url
        with httpx.Client(base_url=url, headers={'Authorization': 'Bearer ' + settings.platform_token}) as operator:
            seeded = operator.post('/api/documents', files={
                'file': ('safe.md', b'# <img src=x onerror=alert(1)>\nPython is a programming language.'),
            })
            assert seeded.status_code == 200
        context = browser.new_context(viewport={'width': width, 'height': 900})
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            page.goto(url + '/?state=must-not-be-forwarded#ai')
            expect(page.locator('#account-login')).to_be_visible()
            expect(page.locator('#legacy-login')).to_be_hidden()
            assert page.locator('#token').is_disabled()
            login = page.locator('#sign-in').get_attribute('href')
            assert parse_qs(urlsplit(login).query) == {'return_to': [prefix + '/#ai']}
            page.locator('#sign-in').click()
            expect(page.locator('#application')).to_be_visible()
            expect(page.locator('#account-identity')).to_contain_text(role)
            expect(page.locator('#account-identity')).to_contain_text('person@example.test')
            assert page.locator('#account-identity img').count() == 0
            assert page.request.get(url + '/api/session').json()['user']['role'] == role
            if role == 'viewer':
                expect(page.locator('#upload-form')).to_be_hidden()
                expect(page.locator('[data-denied=upload]')).to_be_visible()
            else:
                expect(page.locator('#upload-form')).to_be_visible()
            if role == 'viewer':
                denied = page.request.post(url + '/api/train', data={}, headers={'Origin': origin})
                assert denied.status == 403
                assert page.locator('#documents button').count() == 0
            page.locator('#question').fill('What is Python?')
            page.locator('#query-form button[value=chat]').click()
            expect(page.locator('#answer')).to_contain_text('Python is a programming language')
            expect(page.locator('#sources')).to_contain_text('<img src=x onerror=alert(1)>')
            assert page.locator('#sources img').count() == 0
            page.evaluate('window.scrollTo(0, 0)')
            page.screenshot(path=str(tmp_path / f'{role}-rag.png'), full_page=True)
            # A canonical-origin mismatch exercises the real API denial and UI feedback.
            settings.public_url = 'http://localhost:1'
            page.locator('#query-form button[value=search]').click()
            expect(page.locator('#query-status')).to_contain_text('Недостаточно прав')
            settings.public_url = url
            page.locator('[data-page=ml]').click()
            if role == 'viewer':
                expect(page.locator('#train-form')).to_be_hidden()
                expect(page.locator('[data-denied=train]')).to_be_visible()
                expect(page.locator('#seed')).to_be_disabled()
                expect(page.locator('#estimators')).to_be_disabled()
                expect(page.locator('#train-form button')).to_be_disabled()
            else:
                expect(page.locator('#train-form')).to_be_visible()
                exercise_editor_training_after_terminal_job(page, url, terminal)
            for key, target in [('console_url', 'console'), ('mlflow_url', 'mlflow')]:
                assert page.locator(f'#navigation [data-link={key}]').get_attribute('href') == f'https://{target}.platform.localhost:18443/'
            assert page.locator('#navigation ~ [data-sso]').is_visible()
            page.locator('[data-page=developer]').click()
            expect(page.locator('#templates')).to_contain_text('FastAPI')
            page.locator('#tab-guides').click()
            expect(page.locator('#guide-content')).to_contain_text('AI Forge')
            page.reload()
            expect(page.locator('#application')).to_be_visible()
            assert browser_provider['sign_ins'] == 1
            assert_private_browser_state(page)
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
            # Expiry is authoritative on the next HTTP operation, and content clears.
            assert page.request.delete(url + '/api/session', headers={'Origin': origin}).status == 200
            page.locator('[data-page=overview]').click()
            expect(page.locator('#login-view')).to_be_visible()
            expect(page.locator('#login-status')).to_contain_text('Сессия истекла')
            assert page.locator('#account-identity').is_hidden()
            assert page.locator('#account-identity').get_attribute('title') in (None, '')
            page.locator('#sign-in').click()
            expect(page.locator('#application')).to_be_visible()
            page.locator('#logout').click()
            expect(page.locator('#account-login')).to_be_visible()
            assert browser_provider['logouts'] == 1
            assert page.request.get(url + '/api/session').status == 401
            assert_private_browser_state(page)
            assert errors == []
        finally:
            context.close()
