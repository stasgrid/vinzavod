#!/usr/bin/env python3
"""Factory stdin/stdout bridge to an ephemeral real Substrate gVisor actor."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parent


class BridgeFailure(RuntimeError):
    def __init__(self, detail):
        self.detail = detail
        super().__init__(detail['code'])


def failure_details(error, stage, response_body=None):
    category, code = 'runtime', 'bridge_failed'
    if stage == 'input':
        category, code = 'validation', 'invalid_payload'
    elif isinstance(error, subprocess.TimeoutExpired):
        code = stage + '_timeout'
    elif response_body:
        try:
            message = json.loads(response_body).get('error', '')
        except (ValueError, AttributeError):
            message = ''
        if message == 'Generated app health check timed out':
            category, code = 'application', 'health_timeout'
        elif message == 'Generated app exited before health check':
            category, code = 'application', 'app_exited'
        elif response_body.startswith('error resuming actor '):
            code = 'actor_resume_failed'
        elif isinstance(error, urllib.error.HTTPError):
            code = 'actor_http_error'
    return {'category': category, 'code': code, 'stage': stage,
            'exception': type(error).__name__}


def record_attempt(actor, stage, status, error=None):
    value = {'actor': actor, 'stage': stage, 'status': status,
             'timestamp': datetime.now(timezone.utc).isoformat()}
    if error is not None:
        value['error'] = error
    data = json.dumps(value, indent=2)
    (ROOT / 'logs' / f'attempt-{actor}.json').write_text(data)
    temporary = ROOT / 'logs' / f'last-{actor}.tmp'
    temporary.write_text(data)
    temporary.replace(ROOT / 'logs/last-actor-error.json')


def checked_evidence(value):
    if (not isinstance(value, dict) or value.get('ok') is not True
            or value.get('health_status') != 200
            or value.get('runtime') != 'agent-substrate-gvisor'):
        raise RuntimeError('Substrate actor did not confirm a successful health check')
    return value


def main():
    raw = sys.stdin.buffer.read(120001)
    if len(raw) > 120000:
        raise ValueError('Payload too large')
    payload = json.loads(raw)
    if payload.get('version') != 1:
        raise ValueError('Unsupported protocol version')
    env = dict(os.environ, KUBECONFIG=str(ROOT / 'kubeconfig'))
    cli = str(ROOT / 'bin/kubectl-ate')
    actor = 'check-' + uuid.uuid4().hex[:20]
    common = ['-a', 'factory']
    proxy = None
    created = False
    stage = 'create'
    error_body = None
    record_attempt(actor, stage, 'running')
    try:
        # Cleanup also covers a creation whose client timed out after commit.
        created = True
        subprocess.run([cli, 'create', 'actor', actor, *common, '--template', 'file-check-live'],
                       env=env, check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=8)
        stage = 'proxy'
        record_attempt(actor, stage, 'running')
        with socket.socket() as available:
            available.bind(('127.0.0.1', 0))
            port = available.getsockname()[1]
        proxy = subprocess.Popen([cli, 'proxy', 'actor', actor, *common, f'{port}:80'],
                                 env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 8
        while True:
            if proxy.poll() is not None:
                raise RuntimeError('Substrate actor proxy exited')
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=0.2):
                    break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('Substrate actor proxy startup timed out')
                time.sleep(0.05)
        request = urllib.request.Request(f'http://127.0.0.1:{port}/run', data=raw,
                                         headers={'Content-Type': 'application/json'})
        stage = 'execute'
        record_attempt(actor, stage, 'running')
        try:
            with urllib.request.urlopen(request, timeout=23) as response:
                result = checked_evidence(json.load(response))
        except urllib.error.HTTPError as error:
            error_body = error.read(4096).decode('utf-8', errors='replace')
            raise
        result['actor'] = actor
        result['atespace'] = 'factory'
    except Exception as error:
        detail = failure_details(error, stage, error_body)
        detail['actor'] = actor
        if error_body is not None:
            detail['response_body'] = error_body
        record_attempt(actor, stage, 'error', detail)
        raise BridgeFailure(detail) from error
    finally:
        if proxy is not None:
            proxy.terminate()
            try:
                proxy.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proxy.kill()
                proxy.wait()
        if created:
            subprocess.run([cli, 'delete', 'actor', actor, *common], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    record_attempt(actor, 'complete', 'success')
    print(json.dumps(result), flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        detail = error.detail if isinstance(error, BridgeFailure) else failure_details(error, 'input')
        # Detailed response bodies remain local; stderr exposes only metadata.
        detail = {key: value for key, value in detail.items() if key != 'response_body'}
        print(json.dumps({'ok': False, 'error': detail}), file=sys.stderr)
        sys.exit(1)
