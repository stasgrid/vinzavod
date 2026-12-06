"""Run independent Substrate health checks against a stored application."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
from time import monotonic

from agent_runtime import sandbox
from factory.store import now

CONCURRENCY = 4
CHECK_COUNT = 20
RUNTIME = 'agent-substrate-gvisor'
RETRYABLE_CATEGORIES = {'infrastructure', 'runtime'}
PUBLIC_ERRORS = {
    'actor_http_error', 'actor_unavailable', 'app_exit', 'command_failed',
    'command_timeout', 'command_unavailable', 'health_timeout', 'health_unconfirmed',
    'invalid_payload', 'invalid_response', 'runtime_failed',
}


def sandbox_configured():
    try:
        argv = json.loads(os.environ.get('FACTORY_SANDBOX_COMMAND', ''))
    except ValueError:
        return False
    return isinstance(argv, list) and bool(argv) and all(
        isinstance(arg, str) and arg for arg in argv
    )


def new_batch():
    return {
        'status': 'running',
        'concurrency': CONCURRENCY,
        'checks': [{'index': i, 'status': 'queued'} for i in range(1, CHECK_COUNT + 1)],
        'started_at': now(),
    }


def finish_batch(batch, unfinished_error):
    for check in batch['checks']:
        if check['status'] in ('queued', 'running'):
            check.update(status='failed', error=unfinished_error)
    batch['status'] = (
        'completed' if all(check['status'] == 'passed' for check in batch['checks']) else 'failed'
    )
    batch['finished_at'] = now()
    return batch


def check_application(files):
    for attempt in range(2):
        if not os.environ.get('FACTORY_SANDBOX_COMMAND'):
            return {'status': 'failed', 'error': 'sandbox_unavailable'}
        try:
            # Each call to the trusted bridge creates its own actor.
            evidence = sandbox.validate_in_sandbox(files)
            break
        except sandbox.SandboxError as exc:
            if attempt == 0 and exc.category in RETRYABLE_CATEGORIES:
                continue
            error = exc.code if exc.code in PUBLIC_ERRORS else 'sandbox_failed'
            return {'status': 'failed', 'error': error}
        except Exception:
            return {'status': 'failed', 'error': 'sandbox_failed'}

    if (not isinstance(evidence, dict) or evidence.get('ok') is not True
            or evidence.get('health_status') != 200 or evidence.get('runtime') != RUNTIME):
        return {'status': 'failed', 'error': 'unexpected_sandbox_result'}

    result = {'status': 'passed', 'health_status': 200}
    actor = evidence.get('actor')
    if isinstance(actor, str) and re.fullmatch(r'check-[a-z0-9-]{1,57}', actor):
        result['actor'] = actor
    return result


def run_checks(store, task_id, batch, files):
    def record(check, **fields):
        with store.lock:
            check.update(fields)
            store.update(task_id, parallel_checks=batch)

    def run_one(check):
        record(check, status='running')
        start = monotonic()
        result = check_application(files)
        record(check, **result, elapsed_ms=int((monotonic() - start) * 1000))

    with ThreadPoolExecutor(max_workers=CONCURRENCY, thread_name_prefix='substrate-check') as pool:
        for _ in pool.map(run_one, batch['checks']):
            pass
