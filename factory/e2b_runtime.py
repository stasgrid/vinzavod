"""E2B Firecracker transport for artifacts produced by host-side swarm inference."""

from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat
import time
from urllib.parse import urlsplit

from factory import sandbox_checks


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


class _RoleSession:
    def __init__(self, role, sandbox, sandbox_id):
        self._role = role
        self._sandbox = sandbox
        self.sandbox_id = sandbox_id

    def check(self, result, files=None):
        """Check a validated role artifact in this role's sandbox."""
        if self._sandbox is None:
            raise E2BError('session_closed')
        try:
            uploads, script = sandbox_checks.role_check_payload(self._role, result, files)
        except sandbox_checks.InvalidPayload:
            raise E2BError('invalid_payload') from None
        _check(self._sandbox, uploads, script, ('ROLE_OK\n',), 'role_failed', timeout=30)


@contextmanager
def role_session(role):
    """Open a fresh Firecracker sandbox while the host runs inference for one role."""
    if not isinstance(role, str) or role not in sandbox_checks.ROLE_CHECKS:
        raise E2BError('invalid_payload')
    with _sandbox(_ROLE_LIFETIME) as (sandbox, sandbox_id):
        worker = _RoleSession(role, sandbox, sandbox_id)
        try:
            yield worker
        finally:
            worker._sandbox = None


def validate(files):
    """Boot the app and probe it over loopback in a new E2B sandbox."""
    try:
        uploads = sandbox_checks.application_files(files)
    except sandbox_checks.InvalidPayload:
        raise E2BError('invalid_payload') from None
    with _sandbox(_APP_LIFETIME) as (sandbox, sandbox_id):
        output = _check(sandbox, uploads, sandbox_checks.HEALTH_PROGRAM, ('HEALTH_200\n', 'ROOT_FAILED\n'),
                        'health_failed', timeout=25)
        if output == 'ROOT_FAILED\n':
            raise E2BError('root_failed')
    return {'ok': True, 'runtime': RUNTIME, 'health_status': 200, 'sandbox_id': sandbox_id}
