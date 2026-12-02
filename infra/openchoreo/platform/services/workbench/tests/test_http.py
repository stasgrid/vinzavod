def test_authentication_cookie_and_bearer_protect_api(client):
    assert client.get('/health').status_code == 200
    assert client.get('/api/documents').status_code == 401
    assert client.post('/api/session', json={'token': 'wrong'}).status_code == 401
    response = client.post('/api/session', json={'token': 'test-platform-token-not-production'})
    assert response.status_code == 200
    cookie = response.headers['set-cookie']
    assert 'HttpOnly' in cookie and 'SameSite=strict' in cookie
    assert client.get('/api/documents').status_code == 200
    assert client.delete('/api/session', headers={'Origin': 'https://evil.invalid'}).status_code == 403
    assert client.delete('/api/session', headers={'Origin': 'http://testserver'}).status_code == 200
    assert client.get('/api/documents').status_code == 401
    assert client.get('/api/documents', headers={'Authorization': 'Bearer test-platform-token-not-production'}).status_code == 200


def test_upload_list_search_and_delete_documents(authorized):
    response = authorized.post('/api/documents', files={'file': ('python.md', b'# Python\nPython is a programming language.', 'text/markdown')})
    assert response.status_code == 200, response.text
    document = response.json()
    assert document['title'] == 'Python' and document['chunk_count'] == 1
    duplicate = authorized.post('/api/documents', files={'file': ('again.txt', b'# Python\nPython is a programming language.', 'text/plain')})
    assert duplicate.json()['id'] == document['id']
    assert authorized.get('/api/documents').json()['documents'] == [document]
    authorized.post('/api/documents', files={'file': ('plants.txt', b'Plants need water and sunlight.', 'text/plain')})
    sources = authorized.post('/api/search', json={'question': 'What is Python?', 'top_k': 1}).json()['sources']
    assert len(sources) == 1 and sources[0]['document_id'] == document['id']
    assert sources[0]['score'] > .99 and 'programming language' in sources[0]['excerpt']
    assert authorized.delete('/api/documents/' + document['id']).json() == {'deleted': True}
    assert authorized.delete('/api/documents/' + document['id']).status_code == 404
    assert all(d['id'] != document['id'] for d in authorized.get('/api/documents').json()['documents'])


def test_chat_is_source_aware_and_never_fabricates_on_empty_or_unavailable(authorized, ollama):
    assert authorized.post('/api/chat', json={'question': 'What is Python?'}).status_code == 409
    authorized.post('/api/documents', files={'file': ('python.md', b'# Python\nPython is a programming language.', 'text/markdown')})
    response = authorized.post('/api/chat', json={'question': 'What is Python?'})
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer['answer'] == 'Ollama says: Python is a programming language. [1]'
    assert answer['model'] == 'qwen3:0.6b' and answer['latency_ms'] >= 0
    assert answer['sources'][0]['title'] == 'Python'
    ollama['unavailable'] = True
    failed = authorized.post('/api/chat', json={'question': 'What is Python?'})
    assert failed.status_code == 503 and 'answer' not in failed.json()


def test_invalid_uploads_and_bad_embeddings_never_persist(authorized, ollama):
    cases = [('empty.txt', b'  ', 422), ('binary.txt', b'\xff\xfe', 422), ('bad.pdf', b'%PDF-not-a-pdf', 422),
             ('code.exe', b'hello', 415), ('too-large.txt', b'x' * (2 * 1024 * 1024 + 1), 413)]
    for filename, data, expected in cases:
        assert authorized.post('/api/documents', files={'file': (filename, data)}).status_code == expected
    ollama['dimension'] = 3
    assert authorized.post('/api/documents', files={'file': ('bad-vector.txt', b'Python program')}).status_code == 503
    assert authorized.get('/api/documents').json()['documents'] == []
    assert authorized.post('/api/search', json={'question': ' ', 'top_k': 1}).status_code == 422
    assert authorized.post('/api/search', json={'question': 'Python', 'top_k': 99}).status_code == 422


def test_overview_readiness_metrics_and_authored_content(authorized, settings):
    from pathlib import Path
    guides, templates = Path(settings.guide_dir), Path(settings.template_dir)
    guides.mkdir()
    guides.joinpath('first.md').write_text('# First guide\nReal local deployment instructions.')
    starter = templates / 'starter'
    starter.mkdir(parents=True)
    starter.joinpath('manifest.json').write_text('{"name":"FastAPI starter","description":"An authored template"}')
    starter.joinpath('main.py').write_text('print("hello")\n')
    assert authorized.get('/ready').status_code == 200
    overview = authorized.get('/api/overview')
    assert overview.status_code == 200, overview.text
    assert overview.json()['documents'] == 0 and overview.json()['chunks'] == 0
    assert overview.json()['services']['database'] == 'ready'
    assert overview.json()['services']['mlflow'] == 'unavailable'
    assert authorized.get('/api/guide').json()['pages'][0]['title'] == 'First guide'
    template = authorized.get('/api/templates').json()['templates'][0]
    assert template['name'] == 'FastAPI starter' and template['files'] == [{'path': 'main.py', 'content': 'print("hello")\n'}]
    metrics = authorized.get('/metrics')
    assert 'workbench_http_requests_total' in metrics.text and 'workbench_http_request_duration_seconds' in metrics.text
    assert 'test-platform-token' not in metrics.text


def test_base_path_works_with_stripped_gateway_and_root(settings):
    from pathlib import Path
    from fastapi.testclient import TestClient
    from workbench.app import create_app
    static = Path(settings.static_dir)
    static.mkdir()
    static.joinpath('index.html').write_text('<html><head></head><body><script src="static/app.js"></script></body></html>')
    static.joinpath('app.js').write_text('console.log("workbench")')
    for prefix in ('', '/workbench-http'):
        config = settings.model_copy(update={'base_path': prefix})
        # Gateway strips the prefix before forwarding the request.
        with TestClient(create_app(config)) as client:
            page = client.get('/')
            assert page.status_code == 200
            assert f'<base href="{prefix}/">' in page.text
            assert client.get('/static/app.js').status_code == 200
            assert client.get('/docs').status_code == 200
            schema = client.get('/openapi.json').json()
            if prefix:
                assert schema['servers'][0]['url'] == prefix
            response = client.post('/api/session', json={'token': 'test-platform-token-not-production'}, headers={'Origin': 'http://testserver'})
            assert response.status_code == 200
            assert f'Path={prefix or "/"}' in response.headers['set-cookie']
            documents = client.get('/api/documents', headers={'Authorization': 'Bearer test-platform-token-not-production'})
            assert documents.status_code == 200 and documents.headers['cache-control'] == 'no-store'


def test_unicode_bad_tokens_are_unauthorized_and_large_bodies_are_rejected(client):
    assert client.post('/api/session', json={'token': 'неверный пароль'}).status_code == 401
    assert client.get('/api/documents', headers={b'Authorization': 'Bearer неверный'.encode()}).status_code == 401
    assert client.post('/api/session', content=b'x' * 100_000, headers={'Content-Type': 'application/json'}).status_code == 413


def test_only_one_chat_generation_runs_at_a_time(authorized, ollama):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    authorized.post('/api/documents', files={'file': ('python.txt', b'Python is a programming language.')})
    ollama['chat_started'], ollama['chat_gate'] = threading.Event(), threading.Event()
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(authorized.post, '/api/chat', json={'question': 'What is Python?'})
        try:
            assert ollama['chat_started'].wait(timeout=5)
            assert authorized.post('/api/chat', json={'question': 'What is Python?'}).status_code == 503
        finally:
            ollama['chat_gate'].set()
        assert first.result(timeout=5).status_code == 200


def test_extractable_pdf_can_be_uploaded_and_retrieved(authorized):
    import io
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')})
    page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(b'BT /F1 12 Tf 10 280 Td (Python is a programming language.) Tj ET')
    page[NameObject('/Contents')] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    response = authorized.post('/api/documents', files={'file': ('python.pdf', output.getvalue(), 'application/pdf')})
    assert response.status_code == 200, response.text
    sources = authorized.post('/api/search', json={'question': 'What is Python?', 'top_k': 1}).json()['sources']
    assert 'Python is a programming language.' in sources[0]['excerpt']


def test_embedding_float32_overflow_and_underflow_never_persist(authorized, ollama):
    for component in (1e308, 10**400, True, 1e-100):
        ollama['component'] = component
        response = authorized.post('/api/documents', files={'file': ('vector.txt', b'Python vector safety')})
        assert response.status_code == 503, response.text
        assert 'invalid vectors' in response.json()['detail']
        assert authorized.get('/api/documents').json()['documents'] == []


def test_prediction_features_reject_float32_overflow_before_registry_work(authorized):
    for component in (1e308, -1e308, 1e39, True):
        response = authorized.post('/api/predict', json={'features': [component, 2, 3, 4]})
        assert response.status_code == 422, response.text


def test_compressed_pdf_work_budget_rejects_before_extraction_and_service_stays_ready(authorized):
    import io
    import time
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    # Valid PDF content with cheap no-op whitespace: little extracted text, but
    # more than the allowed decoded work. Compressed upload is only a few KiB.
    content = DecodedStreamObject()
    content.set_data(b' ' * (6 * 1024 * 1024))
    page[NameObject('/Contents')] = writer._add_object(content.flate_encode())
    output = io.BytesIO()
    writer.write(output)
    assert len(output.getvalue()) < 20_000
    started = time.monotonic()
    response = authorized.post('/api/documents', files={'file': ('compressed.pdf', output.getvalue(), 'application/pdf')})
    assert response.status_code == 422
    assert 'budget' in response.json()['detail'], response.text
    assert time.monotonic() - started < 8
    assert authorized.get('/ready').status_code == 200
    assert authorized.get('/api/documents').json()['documents'] == []


def test_openapi_describes_responses_and_alternative_cookie_or_bearer_auth(client, settings):
    from fastapi.testclient import TestClient
    from workbench.serving import create_app
    schemas = [client.get('/openapi.json').json()]
    with TestClient(create_app(settings)) as serving:
        schemas.append(serving.get('/openapi.json').json())
    for schema in schemas:
        schemes = schema['components']['securitySchemes']
        assert schemes['BearerToken']['type'] == 'http' and schemes['BearerToken']['scheme'] == 'bearer'
        assert schemes['SessionCookie']['type'] == 'apiKey' and schemes['SessionCookie']['in'] == 'cookie'
        assert schemes['SessionCookie']['name'] == 'workbench_session'
        for path, methods in schema['paths'].items():
            for method, operation in methods.items():
                if not path.startswith('/api/') or path == '/api/auth/config' or (path == '/api/session' and method == 'post'):
                    assert not operation.get('security')
                    continue
                assert {'BearerToken': []} in operation['security']
                assert {'SessionCookie': []} in operation['security']
                success = operation['responses'].get('200', operation['responses'].get('202'))
                reference = success['content']['application/json']['schema']['$ref'].rsplit('/', 1)[1]
                assert schema['components']['schemas'][reference]['properties']
                assert '401' in operation['responses']
        predict = schema['paths']['/api/predict']['post']
        reference = predict['responses']['200']['content']['application/json']['schema']['$ref'].rsplit('/', 1)[1]
        assert set(schema['components']['schemas'][reference]['properties']) == {'prediction', 'label', 'probabilities', 'model_version'}
        assert {'409', '503'} <= set(predict['responses'])
    schema = schemas[0]
    document_ref = schema['paths']['/api/documents']['post']['responses']['200']['content']['application/json']['schema']['$ref'].rsplit('/', 1)[1]
    assert {'id', 'title', 'filename', 'chunk_count', 'created_at'} <= set(schema['components']['schemas'][document_ref]['properties'])


def test_pdf_text_limit_applies_across_pages_and_service_stays_ready(authorized):
    import io
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    writer = PdfWriter()
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')})
    for _ in range(2):
        page = writer.add_blank_page(width=300, height=300)
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): writer._add_object(font)})})
        stream = DecodedStreamObject()
        stream.set_data(b'BT /F1 12 Tf 10 280 Td (' + b'x' * 90_000 + b') Tj ET')
        page[NameObject('/Contents')] = writer._add_object(stream.flate_encode())
    output = io.BytesIO()
    writer.write(output)
    response = authorized.post('/api/documents', files={'file': ('long.pdf', output.getvalue(), 'application/pdf')})
    assert response.status_code == 422 and 'budget' in response.json()['detail']
    assert authorized.get('/ready').status_code == 200
    assert authorized.get('/api/documents').json()['documents'] == []
