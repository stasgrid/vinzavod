"""Role and application checks in disposable Kubernetes Agent Sandbox Kata guests."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import re
import subprocess
from tempfile import TemporaryFile
from threading import Lock
from time import monotonic
from uuid import uuid4

from factory import sandbox_checks

RUNTIME = 'kata-clh'
NAMESPACE = 'vinzavod-validation'
_POOL = 'application-check'
_CONTEXT = 'k3d-openchoreo'
_readiness_lock = Lock()
_last_readiness = None
_checked_at = 0

_MESSAGES = {
    'invalid_payload': 'Недопустимые данные для проверки в Kata.',
    'start_failed': 'Не удалось подготовить песочницу Kata.',
    'runtime_mismatch': 'Выделенный pod не использует Kata.',
    'session_closed': 'Песочница Kata для этой роли уже закрыта.',
    'cleanup_failed': 'Контроллер не подтвердил удаление песочницы Kata.',
    'role_failed': 'Проверка результата роли в Kata не пройдена.',
    'health_failed': 'Приложение в Kata не подтвердило HTTP 200 на /health.',
    'root_failed': 'На / приложение в Kata должно вернуть HTTP 200 и непустой ответ text/html.',
}


class KataError(RuntimeError):
    def __init__(self, code, message=None, **evidence):
        self.evidence = evidence
        self.code = code
        super().__init__(message or _MESSAGES[code])


def _command(args, timeout):
    return ['kubectl', '--context', _CONTEXT, '-n', NAMESPACE, f'--request-timeout={timeout}s', *args]


def _kube(*args, timeout, data=None):
    command = _command(args, timeout)
    return subprocess.run(command, input=data, capture_output=True, check=True, timeout=timeout + 2).stdout


def _read_pool():
    try:
        response = _kube('get', 'sandboxwarmpool/' + _POOL, 'sandboxtemplate/' + _POOL,
                         '--ignore-not-found', '-o', 'json', timeout=4)
        objects = {item['kind']: item for item in json.loads(response)['items']}
        pool = objects.get('SandboxWarmPool', {})
        spec = pool.get('spec', {})
        template = objects.get('SandboxTemplate', {}).get('spec', {}).get('podTemplate', {}).get('spec', {})
        configured = (template.get('runtimeClassName') == RUNTIME and spec.get('replicas', 0) > 0
                      and spec.get('sandboxTemplateRef', {}).get('name') == _POOL)
        ready = pool.get('status', {}).get('readyReplicas') if configured else 0
        return {'configured': configured, 'available': ready > 0 if ready is not None else None,
                'ready_replicas': ready}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return {'configured': None, 'available': None, 'ready_replicas': None}


def readiness():
    global _checked_at, _last_readiness
    with _readiness_lock:
        if _last_readiness is None or monotonic() - _checked_at >= 5:
            _last_readiness = _read_pool()
            _checked_at = monotonic()
        return _last_readiness.copy()


def configured():
    """The pool can allocate a new guest even while its spare capacity is replenished."""
    return readiness()['configured'] is True


def _delete(resource, pod):
    for attempt in range(2):
        try:
            _kube('delete', resource, '--ignore-not-found', '--cascade=foreground',
                  '--wait=true', '--timeout=45s', timeout=50)
            if pod:
                _kube('wait', '--for=delete', 'pod/' + pod, '--timeout=45s', timeout=50)
            return
        except (OSError, subprocess.SubprocessError):
            if attempt == 1:
                raise KataError('cleanup_failed') from None


@contextmanager
def _guest(purpose, minutes, on_progress=None):
    # Choose the name before submitting. A lost create response still has a cleanup target.
    name = 'factory-' + purpose + '-' + uuid4().hex
    resource = 'sandboxclaim/' + name
    shutdown = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    manifest = {'apiVersion':'extensions.agents.x-k8s.io/v1beta1', 'kind':'SandboxClaim',
                'metadata':{'name':name}, 'spec':{'warmPoolRef':{'name':_POOL},
                'lifecycle':{'shutdownTime':shutdown.isoformat(timespec='seconds'), 'shutdownPolicy':'Delete'}}}
    pod = None
    try:
        failure = 'Не удалось создать запрос песочницы Kata.'
        try:
            if on_progress:
                on_progress('requesting', claim=name)
            _kube('create', '-f', '-', timeout=15, data=json.dumps(manifest).encode())
            failure = 'Контроллер не подтвердил готовность песочницы Kata.'
            if on_progress:
                on_progress('waiting')
            _kube('wait', '--for=condition=Ready', resource, '--timeout=120s', timeout=125)
            failure = 'Не удалось определить pod назначенной песочницы Kata.'
            claim = json.loads(_kube('get', resource, '-o', 'json', timeout=10))
            sandbox = claim['status']['sandbox']['name']
            if not isinstance(sandbox, str) or not re.fullmatch(r'[a-z0-9][a-z0-9.-]{0,252}', sandbox):
                raise KataError('start_failed', failure)
            pod = sandbox
            if on_progress:
                on_progress('assigned', pod=pod)
            failure = 'Не удалось прочитать параметры pod песочницы Kata.'
            properties = json.loads(_kube('get', 'pod/' + pod, '-o', 'json', timeout=10))
            if properties['spec']['runtimeClassName'] != RUNTIME:
                raise KataError('runtime_mismatch')
            guest = {'claim':name, 'pod':pod, 'uid':properties['metadata']['uid'],
                     'node':properties['spec']['nodeName'], 'sandbox_id':pod, 'runtime':RUNTIME}
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as error:
            raise KataError('start_failed', failure) from error
        yield guest
    finally:
        _delete(resource, pod)


# Only bounded artifact data crosses stdin. The command is a trusted program.
_PREPARE = """
import json, os, sys, tempfile
from pathlib import Path
os.chdir(tempfile.mkdtemp(dir='/tmp'))
for name, content in json.load(sys.stdin).items():
    if name not in ('app.py', 'index.html', 'result.json'):
        raise ValueError
    Path(name).write_text(content, encoding='utf-8')
print(os.uname().release, flush=True)
"""


def _check(guest, uploads, script, expected, code, timeout):
    data = json.dumps({key: value.decode('utf-8') for key, value in uploads.items()}).encode()
    args = ['exec', '-i', guest['pod'], '-c', 'runner', '--', 'python', '-I', '-B', '-S',
            '-Wignore', '-c', _PREPARE + script]
    try:
        # A guest should emit only its kernel and one marker. Never buffer arbitrary
        # guest output on the host. A full pipe blocks the writer until the timeout.
        with TemporaryFile() as request:
            request.write(data)
            request.seek(0)
            with subprocess.Popen(_command(args, timeout), stdin=request, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL) as command:
                try:
                    if command.wait(timeout=timeout + 2):
                        raise KataError(code)
                    output = command.stdout.read(257)
                finally:
                    if command.poll() is None:
                        command.kill()
        if len(output) > 256:
            raise KataError(code)
        lines = output.decode('ascii').splitlines()
        if len(lines) == 2 and re.fullmatch(r'[a-zA-Z0-9._+-]{1,128}', lines[0]) and re.fullmatch(expected, lines[1]):
            return lines
    except (OSError, UnicodeError, subprocess.SubprocessError):
        pass
    raise KataError(code)


class _Role:
    def __init__(self, role, guest):
        self.role = role
        self.guest = guest
        self.sandbox_id = guest['sandbox_id']

    def check(self, result, files=None):
        if self.guest is None:
            raise KataError('session_closed')
        try:
            uploads, script = sandbox_checks.role_check_payload(self.role, result, files)
        except sandbox_checks.InvalidPayload:
            raise KataError('invalid_payload') from None
        _check(self.guest, uploads, script, 'ROLE_OK', 'role_failed', 30)


@contextmanager
def role_session(role):
    if not isinstance(role, str) or role not in sandbox_checks.ROLE_CHECKS:
        raise KataError('invalid_payload')
    with _guest(role, 27) as guest:
        worker = _Role(role, guest)
        try:
            yield worker
        finally:
            worker.guest = None


def validate(files, *, on_progress=None, check_missing_documents=False):
    try:
        uploads = sandbox_checks.application_files(files)
    except sandbox_checks.InvalidPayload:
        raise KataError('invalid_payload') from None
    with _guest('app', 5, on_progress) as guest:
        if on_progress:
            on_progress('checking', node=guest['node'])
        program = sandbox_checks.KATA_HEALTH_PROGRAM
        success = 'HEALTH_200'
        if check_missing_documents:
            program = sandbox_checks.KATA_MISSING_DOCUMENTS_PROGRAM
            success = r'HEALTH_200:(?:PASS:300000|FAIL:(?:null|-?[0-9]{1,37}))'
        kernel, outcome = _check(guest, uploads, program, success +
                                 r'|APP_EXITED|(?:ROOT|HEALTH)_(?:HTTP_[1-5][0-9]{2}|UNREACHABLE)|ROOT_(?:TYPE|EMPTY)',
                                 'health_failed', 30)
        result = {}
        if check_missing_documents and outcome.startswith('HEALTH_200:'):
            outcome, verdict, actual = outcome.split(':')
            result['business_check'] = sandbox_checks.missing_documents_result(
                None if actual == 'null' else int(actual), verdict == 'PASS')
        if outcome != 'HEALTH_200':
            root = outcome.startswith('ROOT_')
            path = '/' if root else '/health'
            evidence = {'kernel':kernel}
            if root:
                evidence['health_status'] = 200
            if '_HTTP_' in outcome:
                status = int(outcome.rsplit('_', 1)[-1])
                evidence['root_status' if root else 'health_status'] = status
                reason = f'GET {path} вернул HTTP {status}.'
            else:
                reason = {
                    'APP_EXITED':'Процесс приложения завершился до окончания проверки.',
                    'ROOT_TYPE':'GET / вернул HTTP 200 без Content-Type text/html.',
                    'ROOT_EMPTY':'GET / вернул HTTP 200 с пустым телом ответа.',
                    'ROOT_UNREACHABLE':'Не удалось получить ответ на GET /.',
                    'HEALTH_UNREACHABLE':'Приложение не ответило на GET /health за 15 секунд.',
                }[outcome]
                if outcome in ('ROOT_TYPE', 'ROOT_EMPTY'):
                    evidence['root_status'] = 200
            raise KataError('root_failed' if root else 'health_failed', reason, **evidence)
        return {**guest, 'ok':True, 'kernel':kernel, 'health_status':200, 'root_status':200, **result}
