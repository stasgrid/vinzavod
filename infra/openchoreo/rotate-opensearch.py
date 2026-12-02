"""Replace demo internal users with the private administrator, via the admin certificate."""
import json
import subprocess
from pathlib import Path

import bcrypt

base = Path(__file__).parent
password = json.loads((base / 'private/credentials.json').read_text())['opensearch-admin']
password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()
users = '''_meta:
  type: internalusers
  config_version: 2
admin:
  hash: "HASH"
  reserved: true
  backend_roles:
    - admin
  description: Private local platform administrator
'''.replace('HASH', password_hash)
result = subprocess.run([
    str(Path.home() / '.local/bin/kubectl'), '--context', 'k3d-openchoreo', 'exec', '-i',
    '-n', 'openchoreo-observability-plane', 'opensearch-master-0', '--', 'sh', '-c',
    'umask 077; cat > /tmp/openchoreo-internal-users.yml && '
    'plugins/opensearch-security/tools/securityadmin.sh -f /tmp/openchoreo-internal-users.yml '
    '-t internalusers -icl -nhnv -cacert config/root-ca.pem -cert config/kirk.pem '
    '-key config/kirk-key.pem -h localhost; result=$?; rm -f /tmp/openchoreo-internal-users.yml; exit "$result"',
], input=users, text=True, capture_output=True)
if result.returncode:
    raise SystemExit(result.stdout + result.stderr)
print('OpenSearch demo users removed; private administrator password installed.')
