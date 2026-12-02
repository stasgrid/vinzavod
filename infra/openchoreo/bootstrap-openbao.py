import json
import shlex
import subprocess
import time
from pathlib import Path

base = Path(__file__).resolve().parent
kubectl = [str(Path.home() / '.local/bin/kubectl'), '--context', 'k3d-openchoreo']
command = kubectl + ['exec', '-i', '-n', 'openbao', 'openbao-0', '--', 'sh', '-s']

def execute(script):
    return subprocess.run(command, input='export BAO_ADDR=http://127.0.0.1:8200\n' + script, text=True, capture_output=True)

for attempt in range(180):
    result = execute('bao status -format=json\n')
    try:
        status = json.loads(result.stdout)
        break
    except ValueError:
        time.sleep(2)
else:
    raise SystemExit('OpenBao did not start within six minutes')

init_file = base / 'private/openbao-init.json'
if not status['initialized'] and '--unseal-only' in __import__('sys').argv:
    raise SystemExit('Unseal-only refused uninitialized storage; restore the existing backend and recovery material.')
if not status['initialized']:
    result = execute('bao operator init -key-shares=1 -key-threshold=1 -format=json\n')
    if result.returncode:
        raise SystemExit('OpenBao initialization failed: ' + result.stderr)
    # The directory is 0700; set file permissions before writing recovery material.
    init_file.touch(mode=0o600)
    init_file.write_text(result.stdout)
    init_file.chmod(0o600)
initialization = json.loads(init_file.read_text())
if status['sealed']:
    result = execute('bao write sys/unseal key=- >/dev/null <<\'UNSEAL\'\n' + initialization['unseal_keys_b64'][0] + '\nUNSEAL\n')
    if result.returncode:
        raise SystemExit('OpenBao unseal failed: ' + result.stderr)

if '--unseal-only' in __import__('sys').argv:
    print('OpenBao is unsealed.')
    raise SystemExit(0)

credentials = json.loads((base / 'private/credentials.json').read_text())
seed = {
    'backstage-backend-secret': credentials['backstage-backend-secret'],
    'backstage-client-secret': credentials['backstage-portal-secret'],
    'backstage-jenkins-api-key': 'unused',
    'backstage-github-actions-token': 'unused',
    'backstage-github-oauth-client-secret': 'unused',
    'observer-oauth-client-secret': credentials['openchoreo-observer-resource-reader-client-secret'],
    'rca-oauth-client-secret': credentials['openchoreo-rca-agent-secret'],
    'finops-agent-oauth-client-secret': credentials['openchoreo-finops-agent-secret'],
    'opensearch-username': 'admin',
    'opensearch-password': credentials['opensearch-admin'],
    'workload-publisher-oauth': credentials['openchoreo-workload-publisher-secret'],
    'registry-push-secret': json.dumps({'auths': {}}),
}
script = '''set -eu
bao auth list -format=json | grep -q '"kubernetes/"' || bao auth enable kubernetes >/dev/null
bao secrets list -format=json | grep -q '"secret/"' || bao secrets enable -path=secret kv-v2 >/dev/null
bao write auth/kubernetes/config kubernetes_host="https://$KUBERNETES_PORT_443_TCP_ADDR:443" >/dev/null
bao policy write openchoreo-secret-reader-policy - >/dev/null <<'POLICY'
path "secret/data/*" { capabilities = ["read"] }
path "secret/metadata/*" { capabilities = ["list", "read"] }
POLICY
bao policy write openchoreo-secret-writer-policy - >/dev/null <<'POLICY'
path "secret/data/*" { capabilities = ["create", "read", "update", "delete"] }
path "secret/metadata/*" { capabilities = ["create", "read", "update", "delete", "list"] }
POLICY
bao write auth/kubernetes/role/openchoreo-secret-reader-role bound_service_account_names=default bound_service_account_namespaces="dp*" policies=openchoreo-secret-reader-policy ttl=20m >/dev/null
bao write auth/kubernetes/role/openchoreo-secret-writer-role bound_service_account_names=external-secrets-openbao bound_service_account_namespaces=openbao policies=openchoreo-secret-writer-policy ttl=20m >/dev/null
bao audit list -format=json | grep -q '"file/"'
'''
for name, value in seed.items():
    script += 'bao kv put secret/' + name + ' value=' + shlex.quote(value) + ' >/dev/null\n'
result = execute('export BAO_TOKEN=' + shlex.quote(initialization['root_token']) + '\n' + script)
if result.returncode:
    raise SystemExit('OpenBao configuration failed: ' + result.stderr)
print('OpenBao initialized, unsealed, persistent, audited, and configured with private platform credentials.')
