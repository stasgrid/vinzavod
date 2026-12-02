"""Safety invariants for the public platform catalog, including writable state mounts."""
from deploy.render import component_types,infrastructure_types
from deploy.developer import developer_types
from deploy.workflows import training_workflow


def test_catalog_runtime_enforces_restricted_pods_and_writable_state():
    pods=[]
    for kind in component_types()+developer_types():
        for resource in kind['spec']['resources']:
            template=resource['template']
            if template['kind']=='Deployment':pods.append(template['spec']['template']['spec'])
            elif template['kind']=='CronJob':pods.append(template['spec']['jobTemplate']['spec']['template']['spec'])
    pg=infrastructure_types()[0]['spec']['resources'][-1]['template']['spec']['template']['spec'];pods.append(pg)
    assert len(pods)==7
    for pod in pods:
        assert pod['securityContext']['seccompProfile']['type']=='RuntimeDefault'
        assert pod['securityContext']['runAsNonRoot'] is True
        assert pod['automountServiceAccountToken'] is False
        for container in pod['containers']:
            assert container['securityContext']['readOnlyRootFilesystem'] is True
            assert container['securityContext']['allowPrivilegeEscalation'] is False
            assert container['securityContext']['capabilities']['drop']==['ALL']
        assert 'temporary' in str(pod['volumes'])
        assert '/tmp' in str(pod['containers'][0]['volumeMounts'])
    assert '/var/run/postgresql' in str(pg['containers'][0]['volumeMounts'])
    assert '/var/lib/postgresql/data' in str(pg['containers'][0]['volumeMounts'])
    workflow=training_workflow('registry/test@sha256:'+'a'*64)['spec']['runTemplate']['spec']
    assert workflow['securityContext']['seccompProfile']['type']=='RuntimeDefault'
    train=workflow['templates'][0]['container']
    assert train['securityContext']['readOnlyRootFilesystem'] is True
    assert train['volumeMounts']==[{'name':'temporary','mountPath':'/tmp'}]
