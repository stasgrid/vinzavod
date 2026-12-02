"""The acceptance command must provision its own public RAG fact over HTTP."""
from email.parser import BytesParser
from email.policy import default
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import threading
import urllib.error

import pytest

from deploy import smoke


@pytest.mark.parametrize('preexisting', [False, True])
def test_smoke_seeds_its_own_fact_and_preserves_preexisting_documents(tmp_path, monkeypatch, preexisting):
    documents, uploads = {}, []
    observed_fixture = []
    # This public sample is deliberately independent of any previous manual upload.
    fixture_text = '# Orion acceptance sample\nКонтрольный код эксперимента Орион: FORGE-7319.\n'
    fixture_id = hashlib.sha256(fixture_text.encode()).hexdigest()
    if preexisting:
        documents[fixture_id] = {'id': fixture_id, 'title': 'Existing user copy', 'body': fixture_text, 'chunk_count': 1}
    documents['user-document'] = {'id': 'user-document', 'title': 'User notes', 'body': 'Keep this.', 'chunk_count': 1}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, payload):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def do_GET(self):
            if self.path == '/api/documents':
                self.reply({'documents': list(documents.values())})
            elif self.path == '/api/overview':
                self.reply({'documents': len(documents), 'services': {'database': 'ready', 'ollama': 'ready', 'mlflow': 'ready'}})
            else:
                self.send_error(404)

        def do_POST(self):
            body = self.rfile.read(int(self.headers['Content-Length']))
            if self.path == '/api/documents':
                message = BytesParser(policy=default).parsebytes(
                    ('Content-Type: ' + self.headers['Content-Type'] + '\r\n\r\n').encode() + body)
                text = next(message.iter_parts()).get_payload(decode=True).decode()
                identifier = hashlib.sha256(text.encode()).hexdigest()
                uploads.append(identifier)
                record = documents.setdefault(identifier, {'id': identifier, 'title': text.splitlines()[0], 'body': text, 'chunk_count': 1})
                self.reply(record)
            elif self.path == '/api/search':
                self.reply({'sources': [{'title': 'OpenBao', 'excerpt': 'OpenBao restart', 'score': .9}]})
            elif self.path == '/api/chat':
                facts = [item for item in documents.values() if 'FORGE-7319' in item['body']]
                observed_fixture.extend(facts)
                self.reply({'answer': 'FORGE-7319' if facts else 'No source provides the code.', 'sources': [dict(item, document_id=item['id']) for item in facts]})
            elif self.path == '/api/train':
                # Stop before training: this regression is solely the real HTTP seeding path.
                self.send_error(418, 'Reached training after source-backed chat')
            else:
                self.send_error(404)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    root = tmp_path / 'platform'
    (root / 'generated').mkdir(parents=True)
    (root / 'content').mkdir()
    shutil.copytree(Path(smoke.ROOT) / 'content/guides', root / 'content/guides')
    private = tmp_path / 'test-config'
    private.mkdir()
    (private / 'ai-platform.json').write_text(json.dumps({'PLATFORM_TOKEN': 'test-smoke-token-only'}))
    (root / 'generated/runtime.json').write_text(json.dumps({'workbench_url': f'http://127.0.0.1:{server.server_port}'}))
    monkeypatch.setattr(smoke, 'ROOT', root)
    monkeypatch.setattr(smoke, 'PRIVATE', private)
    try:
        for _ in range(2):
            with pytest.raises(urllib.error.HTTPError) as error:
                smoke.main()
            assert error.value.code == 418
            assert 'user-document' in documents
            assert fixture_id in documents
            assert len(documents) == 12
            if preexisting:
                assert documents[fixture_id]['title'] == 'Existing user copy'
        assert observed_fixture and all(item['id'] == fixture_id for item in observed_fixture)
        assert uploads.count(fixture_id) == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
