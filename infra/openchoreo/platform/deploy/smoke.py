"""Real, authenticated end-to-end acceptance and useful documentation seeding."""
import json
import ssl
import time
import urllib.error
import urllib.request

from deploy.apply import ROOT, PRIVATE


def upload_document(request, filename, text):
    boundary = 'AIForgeSeedBoundary'
    data = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            'Content-Type: text/markdown\r\n\r\n' + text + f'\r\n--{boundary}--\r\n').encode()
    return request('/api/documents', data, {'Content-Type': 'multipart/form-data; boundary=' + boundary})


def acceptance_document(request):
    # Retain this harmless public sample for the UI and idempotent reruns.
    # Never delete a record that an identical upload may have already created.
    text = '# Orion acceptance sample\nКонтрольный код эксперимента Орион: FORGE-7319.\n'
    return upload_document(request, 'orion-acceptance.md', text)


def main():
    runtime = json.loads((ROOT / 'generated/runtime.json').read_text())
    token = json.loads((PRIVATE / 'ai-platform.json').read_text())['PLATFORM_TOKEN']
    tls = ssl.create_default_context(cafile=str(PRIVATE/'edge/ca.crt')) if runtime.get('auth_mode')=='oidc' else ssl.create_default_context()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPSHandler(context=tls))
    url = runtime['workbench_url']

    def request(path, data=None, headers=None, base=url):
        all_headers = {'Authorization': 'Bearer ' + token, **(headers or {})}
        if isinstance(data, dict):
            all_headers['Content-Type'] = 'application/json'
            data = json.dumps(data).encode()
        with opener.open(urllib.request.Request(base + path, data=data, headers=all_headers), timeout=180) as response:
            return json.load(response)

    for path in sorted((ROOT / 'content/guides').glob('*.md')):
        result = upload_document(request, path.name, path.read_text())
        print('Indexed', path.name, result['chunk_count'], 'chunks', flush=True)
    overview = request('/api/overview')
    assert overview['documents'] >= 10
    assert all(value == 'ready' for value in overview['services'].values()), overview['services']
    search = request('/api/search', {'question': 'Как разблокировать OpenBao после перезагрузки?', 'top_k': 3})
    assert any('openbao' in (source['title'] + source['excerpt']).lower() for source in search['sources'])
    document = acceptance_document(request)
    chat = request('/api/chat', {'question': 'Какой контрольный код у эксперимента Орион?', 'top_k': 2})
    assert 'FORGE-7319' in chat['answer'] and chat['sources']
    assert any(source['document_id'] == document['id'] for source in chat['sources'])
    print('PASS real embeddings, persistent vector retrieval and local cited generation', flush=True)
    job = request('/api/train', {'seed': 11, 'n_estimators': 60})
    deadline = time.monotonic() + 330
    while time.monotonic() < deadline:
        job = request('/api/jobs/' + job['job_id'])
        if job['status'] in ('succeeded', 'failed'):
            break
        time.sleep(2)
    assert job['status'] == 'succeeded' and job['run_id'], job
    models = request('/api/models')['models']
    assert len(models) >= 3
    prediction = request('/api/predict', {'features': [5.1, 3.5, 1.4, 0.2], 'version': models[0]['version']}, base=runtime['prediction_url'])
    assert prediction['label'] == 'setosa' and len(prediction['probabilities']) == 3
    guides = request('/api/guide')['pages']
    templates = request('/api/templates')['templates']
    assert len(guides) == 10 and len(templates) == 3
    schema = request('/openapi.json')
    assert schema['paths']['/api/chat']['post']['security']
    assert schema['paths']['/api/chat']['post']['responses']['200']['content']['application/json']['schema']
    evidence = {'overview': request('/api/overview'), 'sources': [{'title': x['title'], 'score': x['score']} for x in search['sources']],
                'local_chat': {'answer': chat['answer'], 'model': chat['model'], 'latency_ms': chat['latency_ms']},
                'training_job': job, 'registered_models': models, 'prediction': prediction,
                'guides': len(guides), 'templates': len(templates), 'api_schema': 'typed responses + bearer/cookie security'}
    (ROOT / 'generated/live-smoke.json').write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + '\n')
    print('PASS deployed async training, registered model prediction, guides, starters and typed API', flush=True)


if __name__ == '__main__':
    main()
