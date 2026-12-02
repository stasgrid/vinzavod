"""E2B Firecracker transport for artifacts produced by host-side swarm inference."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import time
from urllib.parse import urlsplit


RUNTIME = 'e2b'
_MAX_KEY_BYTES = 4096
_REQUEST_TIMEOUT = 15
# CPU-bound host model calls can queue behind one another while role sandboxes wait.
_ROLE_LIFETIME = 900
_APP_LIFETIME = 300
_START_ATTEMPTS = 3
_START_RETRY_DELAY = 5
_WORKDIR = '/tmp/software-factory'
_MAX_OUTPUT_CHARS = 64
_ARTIFACT_LIMITS = {'app.py': 60_000, 'index.html': 30_000}
_ROLE_ARTIFACTS = {'server': 'app.py', 'ui': 'index.html'}

_PUBLIC_ERRORS = {
    'missing_key': 'Для E2B нужен ключ API.',
    'missing_sdk': 'SDK E2B недоступен.',
    'unsupported_endpoint': 'Для E2B Embed задайте адреса API и песочниц. Используйте HTTPS или локальный туннель.',
    'start_failed': 'Не удалось запустить песочницу E2B.',
    'cleanup_failed': 'Не удалось завершить песочницу E2B.',
    'session_closed': 'Песочница E2B для этой роли уже закрыта.',
    'invalid_payload': 'Недопустимые данные для проверки в E2B.',
    'role_failed': 'Проверка результата роли в E2B не пройдена.',
    'health_failed': 'Приложение в E2B не подтвердило HTTP 200 на /health.',
    'root_failed': 'На / приложение в E2B должно вернуть HTTP 200 и непустой ответ text/html.',
}


class E2BError(RuntimeError):
    """A public, localized runtime error with a stable code."""

    def __init__(self, code):
        self.code = code
        super().__init__(_PUBLIC_ERRORS[code])


def _clean_key(value):
    value = value.strip()
    if (value and len(value) <= _MAX_KEY_BYTES and value.isascii() and value.isprintable()
            and ' ' not in value):
        return value
    return None


def _api_key(embed):
    variables = ('FACTORY_E2B_EMBED_API_KEY',) if embed else ('E2B_API_KEY', 'FACTORY_E2B_API_KEY')
    for name in variables:
        if key := _clean_key(os.environ.get(name, '')):
            return key

    try:
        config = Path(os.environ.get('XDG_CONFIG_HOME', ''))
        if not config.is_absolute():
            config = Path.home() / '.config'
        path = config / 'software-factory' / ('e2b-embed-key' if embed else 'e2b-key')
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        with os.fdopen(os.open(path, flags), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                return None
            data = stream.read(_MAX_KEY_BYTES + 1)
        if len(data) <= _MAX_KEY_BYTES:
            return _clean_key(data.decode('ascii'))
    except (OSError, RuntimeError, UnicodeError, ValueError):
        pass
    return None


def _sdk():
    try:
        from e2b import Sandbox
    except Exception:
        # Optional until execution. A broken SDK import also counts as unavailable.
        return None
    return Sandbox


def _endpoint(value):
    if any(ord(character) <= 32 or character in '\\?#' for character in value):
        return None
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        return None
    if not url.hostname or url.username is not None or url.path not in ('', '/') or port == 0:
        return None
    if url.scheme == 'https' or (url.scheme == 'http' and url.hostname in ('localhost', '127.0.0.1', '::1')):
        return url
    return None


def dashboard_url():
    """Address of the operator dashboard, when set for this instance."""
    url = _endpoint(os.environ.get('E2B_DASHBOARD_URL', ''))
    return url.geturl().rstrip('/') if url else None


def _connection():
    api_url = os.environ.get('E2B_API_URL', '')
    sandbox_url = os.environ.get('E2B_SANDBOX_URL', '')
    if not (api_url or sandbox_url):
        return {'domain': 'e2b.app', 'api_url': 'https://api.e2b.app'}
    api, sandbox = _endpoint(api_url), _endpoint(sandbox_url)
    if api is None or sandbox is None:
        return None
    return {'template': 'base', 'domain': api.hostname, 'api_url': api.geturl().rstrip('/'),
            'sandbox_url': sandbox.geturl().rstrip('/')}


def configured():
    """Check endpoint settings, host key and SDK without making API calls."""
    connection = _connection()
    return connection is not None and _api_key('sandbox_url' in connection) is not None and _sdk() is not None


@contextmanager
def _sandbox(lifetime):
    connection = _connection()
    if connection is None:
        raise E2BError('unsupported_endpoint')
    key = _api_key('sandbox_url' in connection)
    if key is None:
        raise E2BError('missing_key')
    sdk = _sdk()
    if sdk is None:
        raise E2BError('missing_sdk')
    sandbox = None
    try:
        # A busy control plane can drop one create call; a second attempt usually succeeds.
        for attempt in range(_START_ATTEMPTS):
            try:
                sandbox = sdk.create(
                    **connection, api_key=key, debug=False,
                    timeout=lifetime, request_timeout=_REQUEST_TIMEOUT, secure=True,
                    allow_internet_access=False, network={'allow_public_traffic': False},
                    lifecycle={'on_timeout': 'kill'},
                )
                break
            except Exception:
                if attempt + 1 < _START_ATTEMPTS:
                    time.sleep(_START_RETRY_DELAY)
    finally:
        del key
    if sandbox is None:
        raise E2BError('start_failed') from None

    failed = True
    try:
        sandbox_id = sandbox.sandbox_id
        if not isinstance(sandbox_id, str) or not re.fullmatch(r'[a-z0-9-]{1,64}', sandbox_id):
            raise E2BError('start_failed')
        yield sandbox, sandbox_id
        failed = False
    finally:
        try:
            sandbox.kill(request_timeout=_REQUEST_TIMEOUT)
        except Exception:
            cleanup_failed = True
        else:
            cleanup_failed = False
        if cleanup_failed and not failed:
            raise E2BError('cleanup_failed') from None


def _source(content, limit):
    if isinstance(content, str) and 0 < len(content) <= limit and '\x00' not in content:
        try:
            data = content.encode('utf-8')
        except UnicodeError:
            pass
        else:
            if len(data) <= limit and content.strip():
                return data
    raise E2BError('invalid_payload')


def _json_payload(value):
    try:
        data = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    except (TypeError, ValueError, RecursionError):
        raise E2BError('invalid_payload') from None
    return _source(data, 12_000)


def _application_files(files):
    if isinstance(files, dict) and len(files) <= 3:
        pairs = files.items()
    elif isinstance(files, list) and len(files) <= 3 and all(
            isinstance(item, dict) and item.keys() == {'path', 'content'} for item in files):
        pairs = ((item['path'], item['content']) for item in files)
    else:
        raise E2BError('invalid_payload')

    uploads = {}
    seen = set()
    for name, content in pairs:
        if (not isinstance(name, str) or name in seen
                or (name not in _ARTIFACT_LIMITS and name != 'Dockerfile')):
            raise E2BError('invalid_payload')
        seen.add(name)
        if name in _ARTIFACT_LIMITS:
            uploads[name] = _source(content, _ARTIFACT_LIMITS[name])
    if 'app.py' not in uploads:
        raise E2BError('invalid_payload')
    return uploads


def _check(sandbox, uploads, script, expected, error, *, timeout):
    output = ''

    def collect(chunk):
        nonlocal output
        # Reserve one character beyond the bound to distinguish overflow from a match.
        remaining = _MAX_OUTPUT_CHARS + 1 - len(output)
        output += chunk[:remaining]

    try:
        for name, data in uploads.items():
            sandbox.files.write(f'{_WORKDIR}/{name}', data, request_timeout=_REQUEST_TIMEOUT)
        result = sandbox.commands.run(
            script, cwd=_WORKDIR, shell=['python3', '-I', '-B', '-S', '-Wignore', '-c'],
            timeout=timeout, retain_output=False, on_stdout=collect,
        )
        passed = result.exit_code == 0 and not result.error and output in expected
    except Exception:
        passed = False
    if not passed:
        raise E2BError(error) from None
    return output


_ROLE_PROGRAM = r'''
import json
from pathlib import Path
import re


def check_python():
    compile(Path('app.py').read_bytes(), 'app.py', 'exec', dont_inherit=True)


def check_html():
    document = Path('index.html').read_text(encoding='utf-8')
    if not re.fullmatch(r'\s*(?:<!doctype\s+html\s*>\s*)?<html(?:\s[^>]*)?>.*</html>\s*',
                        document, flags=re.IGNORECASE | re.DOTALL):
        raise ValueError


def check_contract():
    value = json.loads(Path('result.json').read_bytes())
    if not isinstance(value, dict) or value.keys() != {'requirements', 'endpoints', 'ui'}:
        raise ValueError
    for field in ('requirements', 'ui'):
        items = value[field]
        if not isinstance(items, list) or not items or not all(
                isinstance(item, str) and item.strip() for item in items):
            raise ValueError
    endpoints = value['endpoints']
    if not isinstance(endpoints, list) or not all(
            isinstance(item, dict) and item.keys() == {'method', 'path', 'request', 'responses'}
            for item in endpoints):
        raise ValueError


def check_review():
    value = json.loads(Path('result.json').read_bytes())
    if (not isinstance(value, dict) or value.keys() != {'approved', 'errors'}
            or type(value['approved']) is not bool or not isinstance(value['errors'], list)
            or value['approved'] != (not value['errors'])):
        raise ValueError
    for issue in value['errors']:
        if (not isinstance(issue, dict) or issue.keys() != {'artifact', 'message'}
                or issue['artifact'] not in ('app.py', 'index.html', 'both')
                or not isinstance(issue['message'], str) or not issue['message'].strip()):
            raise ValueError
'''

_ROLE_CHECKS = {
    'analyst': 'check_contract()', 'server': 'check_python()',
    'ui': 'check_html()', 'reviewer': 'check_review()',
}
_ARTIFACT_CHECKS = {'app.py': 'check_python()', 'index.html': 'check_html()'}


class _RoleSession:
    def __init__(self, role, sandbox, sandbox_id):
        self._role = role
        self._sandbox = sandbox
        self.sandbox_id = sandbox_id

    def check(self, result, files=None):
        """Check a validated role artifact in this role's sandbox."""
        if self._sandbox is None:
            raise E2BError('session_closed')
        calls = [_ROLE_CHECKS[self._role]]
        if name := _ROLE_ARTIFACTS.get(self._role):
            uploads = {name: _source(result, _ARTIFACT_LIMITS[name])}
        else:
            uploads = {'result.json': _json_payload(result)}
        if files is not None:
            if self._role != 'reviewer':
                raise E2BError('invalid_payload')
            merged = _application_files(files)
            uploads.update(merged)
            calls.extend(_ARTIFACT_CHECKS[name] for name in merged)

        script = _ROLE_PROGRAM + '\n'.join([*calls, "print('ROLE_OK')"])
        _check(self._sandbox, uploads, script, ('ROLE_OK\n',), 'role_failed', timeout=30)


@contextmanager
def role_session(role):
    """Open a fresh Firecracker sandbox while the host runs inference for one role."""
    if not isinstance(role, str) or role not in _ROLE_CHECKS:
        raise E2BError('invalid_payload')
    with _sandbox(_ROLE_LIFETIME) as (sandbox, sandbox_id):
        worker = _RoleSession(role, sandbox, sandbox_id)
        try:
            yield worker
        finally:
            worker._sandbox = None


_HEALTH_PROGRAM = '''
from contextlib import suppress
from http.client import HTTPConnection, HTTPException
import os
import signal
import subprocess
import sys
import time


def responds_ok(path, *, require_html=False):
    try:
        connection = HTTPConnection('127.0.0.1', 8080, timeout=0.5)
        try:
            connection.request('GET', path)
            with connection.getresponse() as response:
                if response.status != 200:
                    return False
                if require_html:
                    content_type = response.getheader('Content-Type', '')
                    return 'text/html' in content_type and bool(response.read(1))
                return True
        finally:
            connection.close()
    except (OSError, HTTPException):
        return False


def probe():
    process = subprocess.Popen(
        [sys.executable, '-I', '-B', '-S', 'app.py'], env={}, start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 15
        while process.poll() is None and time.monotonic() < deadline:
            if responds_ok('/health'):
                if not responds_ok('/', require_html=True):
                    return 'ROOT_FAILED'
                if process.poll() is None:
                    return 'HEALTH_200'
                break
            time.sleep(0.1)
        raise SystemExit(1)
    finally:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=2)


print(probe())
'''


def validate(files):
    """Boot the app and probe it over loopback in a new E2B sandbox."""
    uploads = _application_files(files)
    with _sandbox(_APP_LIFETIME) as (sandbox, sandbox_id):
        output = _check(sandbox, uploads, _HEALTH_PROGRAM, ('HEALTH_200\n', 'ROOT_FAILED\n'),
                        'health_failed', timeout=25)
        if output == 'ROOT_FAILED\n':
            raise E2BError('root_failed')
    return {'ok': True, 'runtime': RUNTIME, 'health_status': 200, 'sandbox_id': sandbox_id}
