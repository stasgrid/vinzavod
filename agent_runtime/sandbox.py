"""Trusted sandbox boundary; never builds a model-authored Dockerfile."""
import json
import os
import subprocess
import uuid

# This harness runs INSIDE the isolated container, alongside the generated app.
HARNESS = '''import subprocess,time,urllib.request,sys,json,os,tempfile
files=json.load(sys.stdin)
os.mkdir('/tmp/app')
os.chdir('/tmp/app')
for file in files:
    with open(file['path'],'w',encoding='utf-8') as f: f.write(file['content'])
errors=tempfile.TemporaryFile()
app=subprocess.Popen([sys.executable,"app.py"],stdout=subprocess.DEVNULL,stderr=errors)
result=None
try:
    for attempt in range(80):
        if app.poll() is not None:
            result={"ok":False,"error":{"kind":"app_exit","returncode":app.returncode}}
            break
        try:
            with urllib.request.urlopen("http://127.0.0.1:8080/health",timeout=0.3) as r:
                if r.status == 200:
                    result={"ok":True,"health_status":200}
                    break
        except Exception: pass
        time.sleep(0.1)
    if result is None: result={"ok":False,"error":{"kind":"health_timeout"}}
finally:
    app.terminate()
    try: app.wait(timeout=1)
    except subprocess.TimeoutExpired: app.kill(); app.wait()
    if not result['ok']:
        errors.seek(0)
        result['error']['stderr']=errors.read(8192).decode('utf-8','replace')
    print(json.dumps(result),flush=True)
'''


class SandboxError(RuntimeError):
    """Public classification plus private, bounded untrusted diagnostic data."""
    def __init__(self, code, category, diagnostics=None):
        self.code = code
        self.category = category
        self.diagnostics = diagnostics or {}
        super().__init__(f'Sandbox failed: {code}; category={category}')


def _text(value):
    if isinstance(value, bytes): value = value.decode('utf-8', 'replace')
    return (value or '')[:16384]


def _invoke(argv, *, timeout=30, **kwargs):
    try:
        return subprocess.run(argv, text=True, capture_output=True, timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise SandboxError('command_timeout', 'infrastructure',
                           {'stdout':_text(exc.stdout),'stderr':_text(exc.stderr)}) from None
    except OSError as exc:
        raise SandboxError('command_unavailable', 'infrastructure',
                           {'exception_type':type(exc).__name__}) from None


def _failure(result, evidence=None, default='unknown'):
    # Substrate's current protocol puts one structured failure document on stderr.
    if evidence is None:
        try: evidence = json.loads(result.stderr)
        except (ValueError, TypeError): pass
    diagnostics = {'exit_code':result.returncode,'stdout':_text(result.stdout),'stderr':_text(result.stderr)}
    error = evidence.get('error') if isinstance(evidence, dict) else None
    if error is not None:
        diagnostics['error'] = _text(json.dumps(error, ensure_ascii=False))
    kind = error.get('kind', error.get('code')) if isinstance(error, dict) else None
    category = error.get('category') if isinstance(error, dict) else None
    if category == 'runtime':
        if kind == 'actor_resume_failed':
            return SandboxError('actor_unavailable', 'infrastructure', diagnostics)
        if isinstance(kind, str) and kind.endswith('_timeout'):
            return SandboxError('command_timeout', 'infrastructure', diagnostics)
        return SandboxError('runtime_failed', 'infrastructure', diagnostics)
    if category == 'validation':
        return SandboxError('invalid_payload', 'configuration', diagnostics)
    if category == 'application' and kind == 'app_exited':
        return SandboxError('app_exit', 'app', diagnostics)
    if kind in {'actor_unavailable','resume_failed'}:
        return SandboxError('actor_unavailable', 'infrastructure', diagnostics)
    if kind in {'app_exit','health_timeout'}:
        return SandboxError(kind, 'app', diagnostics)
    if error == 'Generated app exited before health check':
        return SandboxError('app_exit', 'app', diagnostics)
    if error == 'Generated app health check timed out':
        return SandboxError('health_timeout', 'app', diagnostics)
    raw = (str(error or '') + diagnostics['stderr'] + diagnostics['stdout']).lower()
    if any(marker in raw for marker in ('error resuming actor','actor proxy exited','actor proxy startup timed out')):
        return SandboxError('actor_unavailable', 'infrastructure', diagnostics)
    return SandboxError('command_failed' if result.returncode else 'health_unconfirmed', default, diagnostics)


def _checked(argv, *, timeout=30, **kwargs):
    result = _invoke(argv, timeout=timeout, **kwargs)
    if result.returncode:
        raise _failure(result, default='infrastructure')
    return result.stdout


def validate_in_sandbox(files: list[dict], *, timeout: float = 45) -> dict:
    """Check /health in Docker or a trusted remote bridge (e.g. Substrate).

    FACTORY_SANDBOX_COMMAND is a JSON argv array, never a shell command.
    It receives one JSON document on stdin, returns {ok:true,health_status:200}.
    The bridge MUST execute untrusted files only in an isolated remote sandbox.
    """
    command = os.environ.get('FACTORY_SANDBOX_COMMAND')
    if command:
        try: argv = json.loads(command)
        except ValueError: raise ValueError('Sandbox command must be a JSON argv array') from None
        if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x for x in argv):
            raise ValueError('Sandbox command must be a nonempty JSON argv array')
        process = _invoke(argv, timeout=min(45, timeout), input=json.dumps({
            'version': 1, 'files': files, 'port': 8080, 'health_path': '/health',
            'timeout_seconds': 20, 'image': 'python:3.12-alpine',
        }, ensure_ascii=False))
        output = process.stdout
        try: remote_evidence = json.loads(output)
        except (ValueError, TypeError): remote_evidence = None
        if process.returncode:
            raise _failure(process, remote_evidence)
    else:
        name = 'factory-check-' + uuid.uuid4().hex
        try:
            _checked(['docker', 'create', '--name', name, '--network', 'none',
                      '--read-only', '--tmpfs', '/tmp:rw,noexec,nosuid,size=16m',
                      '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                      '--pids-limit', '32', '--memory', '128m', '--cpus', '1',
                      '--user', '65534:65534', '--workdir', '/tmp', '--interactive',
                      '--env', 'PYTHONDONTWRITEBYTECODE=1', '--pull', 'never',
                      'python:3.12-alpine', 'python', '-I', '-c', HARNESS])
            output = _checked(['docker', 'start', '--attach', '--interactive', name],
                              input=json.dumps(files))
        finally:
            # Remove even a timed-out or crashed container, including its writable layer.
            subprocess.run(['docker', 'rm', '--force', name], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=10, check=False)
    try: evidence = json.loads(output)
    except (ValueError, TypeError):
        raise SandboxError('invalid_response', 'unknown', {'stdout':_text(output)}) from None
    if not isinstance(evidence, dict) or evidence.get('ok') is not True or evidence.get('health_status') != 200:
        failure_process = process if command else subprocess.CompletedProcess([], 0, output, '')
        raise _failure(failure_process, evidence)

    if not command:
        evidence['runtime'] = 'docker'
    return evidence
