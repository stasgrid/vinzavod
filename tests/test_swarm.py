import json
from threading import Barrier, get_ident

import pytest

from factory import swarm


CONTRACT = {
    'requirements': ['Show a greeting'],
    'endpoints': [{
        'method': 'GET',
        'path': '/api/greeting',
        'request': None,
        'responses': {'200': {'text': 'string'}},
    }],
    'ui': ['Display the greeting'],
}
APP = """from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"text": "hello"}'
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

if __name__ == '__main__':
    HTTPServer(('0.0.0.0', 8080), Handler).serve_forever()
"""
HTML = '<!doctype html><html><body><h1>Greeting</h1></body></html>'
FILES = [{'path': 'app.py', 'content': APP}, {'path': 'index.html', 'content': HTML}]
RESPONSES = {
    'analyst': {'contract': CONTRACT},
    'server': {'files': {'app.py': APP}},
    'ui': {'files': {'index.html': HTML}},
    'reviewer': {'approved': True, 'errors': []},
}


@pytest.fixture
def run_swarm(tmp_path):
    events = []
    output_dir = tmp_path / 'output'

    def run(runner, profile='standard'):
        caller = get_ident()

        def notify(role, status, **evidence):
            assert get_ident() == caller
            assert evidence.keys() <= {'summary', 'duration_ms', 'artifact'}
            events.append((role, status, evidence))

        return swarm.generate('Create a greeting page', profile, notify, model_runner=runner)

    return run, events, output_dir


def test_generate_passes_one_contract_to_parallel_workers_and_reviews_merged_files(run_swarm):
    run, events, output_dir = run_swarm
    parallel = Barrier(2, timeout=5)
    completed = set()

    def model(role, system, data):
        assert data['prompt'] == 'Create a greeting page'
        assert data['profile'] == 'postgres'
        if role in {'server', 'ui'}:
            assert ('analyst', 'done') in [(r, s) for r, s, _ in events]
            assert data['contract'] == CONTRACT
            assert 'DATABASE_URL' in system
            parallel.wait()
        if role == 'reviewer':
            assert completed == {'analyst', 'server', 'ui'}
            assert data['files'] == {'app.py': APP, 'index.html': HTML}
        completed.add(role)
        return json.dumps(RESPONSES[role])

    assert run(model, profile='postgres') == FILES
    assert not output_dir.exists()
    assert [(r, s) for r, s, _ in events[:4]] == [
        (role, 'queued') for role in ('analyst', 'server', 'ui', 'reviewer')
    ]
    for role in RESPONSES:
        assert [s for r, s, _ in events if r == role] == ['queued', 'running', 'done']
    assert all('duration_ms' in e and e['duration_ms'] >= 0 for _, s, e in events if s == 'done')


@pytest.mark.parametrize(('role', 'raw'), [
    ('analyst', '{"contract":{"requirements":["Greeting"],"endpoints":[{}],"ui":["Greeting"]}}'),
    ('analyst', '{"contract":{},"contract":{}}'),
    ('server', '{"files":{"app.py":"print(1)","Dockerfile":"unexpected"}}'),
    ('server', '{"files":{"app.py":"return 1"}}'),
    ('server', '{"files":{"app.py":"placeholder"}}'),
    ('server', json.dumps({'files': {'app.py': 'import subprocess\n' + APP}})),
    ('server', json.dumps({'files': {'app.py': 'import os\nos.system("true")\n' + APP}})),
    ('server', json.dumps({'files': {'app.py': 'import psycopg\n' + APP}})),
    ('ui', '{"files":{"index.html":"<h1>Fragment</h1>"}}'),
    ('reviewer', '{"approved":"true","errors":[]}'),
    ('reviewer', '{"approved":false,"errors":[]}'),
    ('reviewer', '{"approved":true,"errors":[{"artifact":"app.py","message":"Failure"}]}'),
])
def test_rejects_invalid_role_output(run_swarm, role, raw):
    run, events, output_dir = run_swarm

    def model(current_role, system, data):
        return raw if current_role == role else json.dumps(RESPONSES[current_role])

    with pytest.raises(ValueError):
        run(model)
    assert [s for r, s, _ in events if r == role] == ['queued', 'running', 'failed']
    assert not output_dir.exists()
    if role in {'server', 'ui'}:
        sibling = 'ui' if role == 'server' else 'server'
        assert [(r, s) for r, s, _ in events if r == sibling][-1] == (sibling, 'done')
        assert [s for r, s, _ in events if r == 'reviewer'] == ['queued']


def test_postgres_rejects_eager_driver_import(run_swarm):
    run, events, _ = run_swarm

    def model(role, system, data):
        if role == 'server':
            return json.dumps({'files': {'app.py': 'import psycopg\n' + APP}})
        return json.dumps(RESPONSES[role])

    with pytest.raises(ValueError, match='inside a function'):
        run(model, profile='postgres')
    assert any(role == 'server' and status == 'failed' for role, status, _ in events)


def test_syntax_repair_receives_previous_candidate_and_error_position(run_swarm):
    run, _, _ = run_swarm
    broken = json.dumps({'files':{'app.py':'from http.server import\n'}})

    def model(role, system, data):
        if role == 'server':
            if 'previous_response' not in data:
                return broken
            assert data['previous_response'] == broken
            assert 'line 1' in system
        return json.dumps(RESPONSES[role])

    assert run(model) == FILES


def test_postgres_accepts_a_deferred_driver_import_without_loading_it(run_swarm):
    run, _, _ = run_swarm
    app = '''from os import getenv

def check_database():
    import psycopg
    with psycopg.connect(getenv('DATABASE_URL'), connect_timeout=2) as connection:
        return connection.execute('SELECT 1').fetchone() == (1,)

''' + APP

    def model(role, system, data):
        if role == 'server':
            return json.dumps({'files': {'app.py': app}})
        return json.dumps(RESPONSES[role])

    assert run(model, profile='postgres') == [{'path': 'app.py', 'content': app}, FILES[1]]


@pytest.mark.parametrize('accept_repair', [True, False])
def test_reviewer_verifies_one_targeted_repair(run_swarm, accept_repair):
    run, events, _ = run_swarm
    changed_html = HTML.replace('Greeting', 'New greeting')
    issue = {'artifact': 'index.html', 'message': 'The heading needs to say New greeting.'}
    rejection = {'approved': False, 'errors': [issue]}

    def model(role, system, data):
        if role == 'reviewer':
            assert data['files']['app.py'] == APP
            if data['files']['index.html'] == HTML or not accept_repair:
                return json.dumps(rejection)
            assert data['files']['index.html'] == changed_html
        if role == 'ui' and 'errors' in data:
            assert data['errors'] == [issue]
            assert data['files'] == {'app.py': APP, 'index.html': HTML}
            return json.dumps({'files': {'index.html': changed_html}})
        return json.dumps(RESPONSES[role])

    if accept_repair:
        assert run(model) == [FILES[0], {'path': 'index.html', 'content': changed_html}]
    else:
        with pytest.raises(swarm.SwarmReviewError) as exc:
            run(model)
        assert exc.value.approved is False
        assert exc.value.errors == [issue]
    assert [s for r, s, _ in events if r == 'server'] == ['queued', 'running', 'done']
    assert [s for r, s, _ in events if r == 'ui'] == ['queued', 'running', 'done'] * 2
    assert [s for r, s, _ in events if r == 'reviewer'] == [
        'queued', 'running', 'failed', 'queued', 'running', 'done' if accept_repair else 'failed',
    ]
    assert all(issue['message'] not in str(evidence) for _, _, evidence in events)


def test_review_rejects_issues_requiring_changes_in_both_files(run_swarm):
    run, events, _ = run_swarm
    issue = {'artifact': 'both', 'message': 'Both files omit a required workflow.'}

    def model(role, system, data):
        return json.dumps({'approved': False, 'errors': [issue]} if role == 'reviewer' else RESPONSES[role])

    with pytest.raises(swarm.SwarmReviewError) as exc:
        run(model)
    assert exc.value.errors == [issue]
    assert sum(status == 'running' for _, status, _ in events) == 4


def test_rejects_invalid_profile_before_queueing_roles():

    def notify(*args, **kwargs):
        pytest.fail('No role can be queued with an invalid profile')

    with pytest.raises(ValueError, match='Swarm profile'):
        swarm.generate('Create a greeting page', 'invalid', notify, model_runner=lambda *_: None)
