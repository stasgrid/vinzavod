from fastapi.testclient import TestClient
from factory.preview import create_preview_app

def test_preview_rejects_unknown_hosts_and_inactive_tasks(tmp_path):
    client=TestClient(create_preview_app(tmp_path))
    assert client.get('/',headers={'host':'attacker.example'}).status_code==404
    assert client.get('/',headers={'host':'abcdefabcdef-development.localhost:8788'}).status_code==404
