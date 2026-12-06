"""Bounded artifact payloads and trusted Python programs for sandbox validation."""
import json


class InvalidPayload(ValueError):
    """An artifact is not a supported UTF-8 role or application payload."""


_ARTIFACT_LIMITS = {'app.py': 60_000, 'index.html': 30_000}
_ROLE_ARTIFACTS = {'server': 'app.py', 'ui': 'index.html'}

def _source(content, limit):
    if isinstance(content, str) and 0 < len(content) <= limit and '\x00' not in content:
        try:
            data = content.encode('utf-8')
        except UnicodeError:
            pass
        else:
            if len(data) <= limit and content.strip():
                return data
    raise InvalidPayload('Invalid sandbox artifact')


def _json_payload(value):
    try:
        data = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    except (TypeError, ValueError, RecursionError):
        raise InvalidPayload('Invalid sandbox artifact') from None
    return _source(data, 12_000)


def application_files(files):
    if isinstance(files, dict) and len(files) <= 3:
        pairs = files.items()
    elif isinstance(files, list) and len(files) <= 3 and all(
            isinstance(item, dict) and item.keys() == {'path', 'content'} for item in files):
        pairs = ((item['path'], item['content']) for item in files)
    else:
        raise InvalidPayload('Invalid sandbox artifact')

    uploads = {}
    seen = set()
    for name, content in pairs:
        if (not isinstance(name, str) or name in seen
                or (name not in _ARTIFACT_LIMITS and name != 'Dockerfile')):
            raise InvalidPayload('Invalid sandbox artifact')
        seen.add(name)
        if name in _ARTIFACT_LIMITS:
            uploads[name] = _source(content, _ARTIFACT_LIMITS[name])
    if 'app.py' not in uploads:
        raise InvalidPayload('Invalid sandbox artifact')
    return uploads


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

ROLE_CHECKS = {
    'analyst': 'check_contract()', 'server': 'check_python()',
    'ui': 'check_html()', 'reviewer': 'check_review()',
}
_ARTIFACT_CHECKS = {'app.py': 'check_python()', 'index.html': 'check_html()'}


def role_check_payload(role, result, files=None):
    """Prepare bounded inputs and the trusted checker shared by sandbox transports."""
    if not isinstance(role, str) or role not in ROLE_CHECKS:
        raise InvalidPayload('Invalid sandbox artifact')
    calls = [ROLE_CHECKS[role]]
    if name := _ROLE_ARTIFACTS.get(role):
        uploads = {name: _source(result, _ARTIFACT_LIMITS[name])}
    else:
        uploads = {'result.json': _json_payload(result)}
    if files is not None:
        if role != 'reviewer':
            raise InvalidPayload('Invalid sandbox artifact')
        merged = application_files(files)
        uploads.update(merged)
        calls.extend(_ARTIFACT_CHECKS[name] for name in merged)

    script = _ROLE_PROGRAM + '\n'.join([*calls, "print('ROLE_OK')"])
    return uploads, script


_HTTP_PROBE = '''
from contextlib import suppress
from http.client import HTTPConnection, HTTPException
import os
import signal
import subprocess
import sys
import time


def probe_path(path, *, require_html=False):
    try:
        connection = HTTPConnection('127.0.0.1', 8080, timeout=0.5)
        try:
            connection.request('GET', path)
            with connection.getresponse() as response:
                if response.status != 200:
                    return 'HTTP_' + str(response.status)
                if require_html:
                    content_type = response.getheader('Content-Type', '')
                    if 'text/html' not in content_type:
                        return 'TYPE'
                    if not response.read(1):
                        return 'EMPTY'
                return 'OK'
        finally:
            connection.close()
    except (OSError, HTTPException):
        return 'UNREACHABLE'


def probe(on_ready=None):
    process = subprocess.Popen(
        [sys.executable, '-I', '-B', '-S', 'app.py'], env={}, start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 15
        health = 'UNREACHABLE'
        while process.poll() is None and time.monotonic() < deadline:
            health = probe_path('/health')
            if health == 'OK':
                root = probe_path('/', require_html=True)
                if root != 'OK':
                    return 'ROOT_' + root
                if process.poll() is None:
                    return on_ready() if on_ready else 'HEALTH_200'
                break
            time.sleep(0.1)
        return 'APP_EXITED' if process.poll() is not None else 'HEALTH_' + health
    finally:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=2)


'''

KATA_HEALTH_PROGRAM = _HTTP_PROBE + 'print(probe())'

MISSING_DOCUMENTS_SCENARIO = 'missing-documents-v1'


def missing_documents_result(actual=None, passed=False):
    return {'name':'Расхождение суммы по документу', 'expected_kopecks':300000,
            'actual_kopecks':actual, 'passed':passed}


KATA_MISSING_DOCUMENTS_PROGRAM = _HTTP_PROBE + '''
import json


def check_document():
    key = {'party':'ООО «Север»', 'document':'УПД-0148'}
    payload = {'expected':[{**key, 'amount':'48000.00'}], 'received':[{**key, 'amount':'45000.00'}]}
    connection = HTTPConnection('127.0.0.1', 8080, timeout=2)
    invalid = 'HEALTH_200:FAIL:null'
    try:
        connection.request('POST', '/api/reconcile', json.dumps(payload).encode(),
                           {'Content-Type':'application/json'})
        with connection.getresponse() as response:
            if response.status != 200:
                return invalid
            body = response.read(65537)
        if len(body) > 65536:
            return invalid
        rows = json.loads(body)['rows']
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            return invalid
        row = rows[0]
        if any(row.get(k) != v for k, v in key.items()):
            return invalid
        actual = row.get('difference_kopecks')
        if type(actual) is not int or actual.bit_length() > 120:
            return invalid
        totals = {'expected_kopecks':4800000, 'actual_kopecks':4500000, 'difference_kopecks':300000}
        passed = row.get('status') == 'difference' and all(
            type(row.get(k)) is int and row[k] == v for k, v in totals.items())
        return 'HEALTH_200:' + ('PASS:' if passed else 'FAIL:') + str(actual)
    except (OSError, HTTPException, ValueError, TypeError, KeyError, RecursionError):
        return invalid
    finally:
        connection.close()


print(probe(check_document))
'''

# Preserve the two markers understood by the archived E2B runner.
HEALTH_PROGRAM = _HTTP_PROBE + '''
outcome = probe()
if outcome.startswith('ROOT_'):
    print('ROOT_FAILED')
elif outcome == 'HEALTH_200':
    print(outcome)
else:
    raise SystemExit(1)
'''
