import pytest
from factory import cluster
from factory.cluster import manifests, validate_files


def test_approved_openchoreo_manifest_has_immutable_image_and_release_creation():
    docs=manifests('orders-aabb','registry.local/orders@sha256:abc','Заявки')
    component, workload=docs
    assert component['kind']=='Component'
    assert component['spec']['autoDeploy'] is True
    assert workload['spec']['container']['image']=='registry.local/orders@sha256:abc'
    assert workload['spec']['endpoints']['http']['port']==8080


def test_reject_escape_and_oversized_generated_content():
    for files in ([{'path':'../escape','content':'x'}],[{'path':'/etc/passwd','content':'x'}],[{'path':'app.py','content':'x'*300001}]):
        with pytest.raises(ValueError): validate_files(files)
    assert validate_files([{'path':'app.py','content':'print(1)'}])[0]['path']=='app.py'

def test_rejects_git_metadata_attributes_and_unreviewed_build_inputs():
    for path in ['.git/config','.gitattributes','helper.py','nested/app.py']:
        with pytest.raises(ValueError): validate_files([{'path':path,'content':'x'}])


def test_postgres_uses_the_factory_component_type():
    from factory.cluster import POSTGRES_COMPONENT_TYPE

    component, workload = manifests('orders-aabb', 'registry.local/orders:1', 'Заявки', database=True)
    assert component['spec']['componentType']['name'] == f'deployment/{POSTGRES_COMPONENT_TYPE}'
    assert 'secretName' not in component['spec']['parameters']
    assert 'env' not in workload['spec']['container']


@pytest.mark.parametrize(('status', 'body', 'expected'), [
    (200, b'', 'HTTP 200'),
    (200, b'ok', 'ok'),
    (503, b'ok', None),
])
def test_release_health_uses_http_status_even_when_success_body_is_empty(monkeypatch, status, body, expected):
    def probe(namespace, component, method, path):
        assert (namespace, component, method, path) == ('dev', 'orders', 'GET', '/health')
        return status, {}, body

    monkeypatch.setattr(cluster, 'proxy_service', probe)
    assert cluster.health('dev', 'orders') == expected
