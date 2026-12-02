import json
import secrets
import sys
from pathlib import Path

import yaml

base = Path(__file__).resolve().parent
root = base / 'openchoreo-1.3.3'
private = base / 'private'
credentials_path = private / 'credentials.json'
if (private / '.prepared').exists():
    print('Secure configuration already prepared; preserving credentials and bootstrap.')
    sys.exit(0)
if credentials_path.exists():
    credentials = json.loads(credentials_path.read_text())
else:
    credentials = {}

def password(name):
    return credentials.setdefault(name, 'Oc!9' + secrets.token_urlsafe(32))

def save(path, data):
    path.write_text(yaml.safe_dump(data, sort_keys=False))

config_path = root / 'install/k3d/single-cluster/config.yaml'
config = yaml.safe_load(config_path.read_text())
config['network'] = 'openchoreo-private'
config['kubeAPI']['hostIP'] = '127.0.0.1'
config['ports'] = []
for host_port, container_port, addresses in [
    (18080, 8080, ['127.0.0.1', '172.29.0.1']),
    (19080, 19080, ['127.0.0.1', '172.29.0.1']),
    (11080, 11080, ['127.0.0.1', '172.29.0.1']),
    (10082, 10082, ['172.29.0.1']),
    (30443, 30443, ['127.0.0.1']),
]:
    for address in addresses:
        config['ports'].append({'port': f'{address}:{host_port}:{container_port}', 'nodeFilters': ['loadbalancer']})
extra = config['options']['k3s']['extraArgs']
if not any(a['arg'] == '--secrets-encryption' for a in extra):
    extra.append({'arg': '--secrets-encryption', 'nodeFilters': ['server:*']})
save(config_path, config)

thunder_path = root / 'install/k3d/common/values-thunder.yaml'
thunder = yaml.safe_load(thunder_path.read_text())
bootstrap = thunder['bootstrap']['scripts']
replacements = {
    'Admin@123': password('admin@openchoreo.dev'),
    'Dev@123': password('developer@openchoreo.dev'),
    'PE@123': password('platform-engineer@openchoreo.dev'),
    'SRE@123': password('sre@openchoreo.dev'),
}
for filename, content in bootstrap.items():
    for old, new in replacements.items():
        content = content.replace(old, new)
    content = content.replace('allowSelfRegistration: true', 'allowSelfRegistration: false')
    documents = list(yaml.safe_load_all(content))
    def replace_client_secrets(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key == 'clientSecret' and isinstance(child, str):
                    value[key] = password(child)
                else:
                    replace_client_secrets(child)
        elif isinstance(value, list):
            for child in value:
                replace_client_secrets(child)
    replace_client_secrets(documents)
    bootstrap[filename] = yaml.safe_dump_all(documents, sort_keys=False)
save(private / 'thunder-bootstrap.yaml', {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'thunder-bootstrap-private', 'namespace': 'thunder'}, 'type': 'Opaque', 'stringData': bootstrap})
thunder['bootstrap']['scripts'] = {}
thunder['persistence'] = {'enabled': True, 'size': '2Gi'}
thunder['setup']['admin'] = {'passwordRef': {'name': 'thunder-admin-private', 'key': 'password'}}
thunder['setup']['extraVolumes'] = [{'name': 'bootstrap-private', 'secret': {'secretName': 'thunder-bootstrap-private', 'defaultMode': 420}}]
thunder['setup']['extraVolumeMounts'] = [{'name': 'bootstrap-private', 'mountPath': '/opt/thunderid/bootstrap/' + filename, 'subPath': filename, 'readOnly': True} for filename in bootstrap]
save(private / 'thunder-admin.yaml', {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'thunder-admin-private', 'namespace': 'thunder'}, 'type': 'Opaque', 'stringData': {'password': password('thunder-system-admin')}})
save(thunder_path, thunder)

openbao_path = root / 'install/k3d/common/values-openbao.yaml'
openbao = {'injector': {'enabled': False}, 'server': {
    'dev': {'enabled': False},
    'standalone': {'enabled': True, 'config': '''ui = false
listener "tcp" {
  tls_disable = 1
  address = "[::]:8200"
  cluster_address = "[::]:8201"
}
storage "file" {
  path = "/openbao/data"
}
disable_mlock = true
audit "file" "file" {
  options {
    file_path = "/openbao/audit/audit.log"
    log_raw = "false"
    mode = "0600"
  }
}
'''},
    'dataStorage': {'enabled': True, 'size': '2Gi'},
    'auditStorage': {'enabled': True, 'size': '1Gi'},
    'postStart': [],
    'resources': {'requests': {'cpu': '100m', 'memory': '128Mi'}, 'limits': {'memory': '512Mi'}},
}}
save(openbao_path, openbao)

cp_path = root / 'install/k3d/single-cluster/values-cp.yaml'
cp = yaml.safe_load(cp_path.read_text())
cp['backstage']['database'] = {'sqlite': {'persistence': {'enabled': True, 'size': '2Gi'}}}
cp['openchoreoApi']['config']['remoteConnect']['agentImage']['tag'] = '1.3.3'
save(cp_path, cp)
wp_path = root / 'install/k3d/single-cluster/values-wp.yaml'
wp = yaml.safe_load(wp_path.read_text())
wp['argo-workflows']['server']['enabled'] = False
save(wp_path, wp)

# The publisher receives its OAuth credential through a Secret, never a Workflow parameter.
template_path = root / 'samples/getting-started/workflow-templates/generate-workload-k3d.yaml'
template = yaml.safe_load(template_path.read_text())
for item in template['spec']['templates']:
    for parameter in item.get('inputs', {}).get('parameters', []):
        if parameter['name'] == 'oauth-client-secret':
            parameter['default'] = ''
    for container_key in ('container', 'script'):
        for env in item.get(container_key, {}).get('env', []):
            if env['name'] == 'CLIENT_SECRET':
                env.pop('value', None)
                env['valueFrom'] = {'secretKeyRef': {'name': '{{workflow.name}}-publisher-oauth', 'key': 'client-secret'}}
save(template_path, template)
save(private / 'publisher-secret.yaml', {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'workload-publisher-oauth', 'namespace': 'openchoreo-workflow-plane'}, 'type': 'Opaque', 'stringData': {'client-secret': password('openchoreo-workload-publisher-secret')}})

credentials['opensearch-admin'] = password('opensearch-admin')
credentials['backstage-backend-secret'] = password('backstage-backend-secret')
credentials_path.write_text(json.dumps(credentials, indent=2) + '\n')
for path in private.iterdir():
    if path.is_file():
        path.chmod(0o600)
(private / '.prepared').touch(mode=0o600)
print('Prepared private credentials, encrypted Kubernetes secrets, persistent stores, and restricted ports.')
