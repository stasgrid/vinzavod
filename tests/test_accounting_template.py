from fastapi.testclient import TestClient
from factory.app import create_app


def test_business_scenario_is_saved_only_when_selected(tmp_path):
    draft = dict(title='Документы', prompt='Сверить суммы', slug='accounting', start=False)
    with TestClient(create_app(tmp_path, start_workers=False), base_url='http://127.0.0.1') as client:
        selected = client.post('/api/tasks', json={**draft, 'business_scenario':'missing-documents-v1'})
        assert selected.status_code == 201
        assert client.get('/api/tasks/' + selected.json()['id']).json()['business_scenario'] == 'missing-documents-v1'
        assert 'business_scenario' not in client.post('/api/tasks', json=draft).json()
        assert client.post('/api/tasks', json={**draft, 'business_scenario':'unknown'}).status_code == 422
