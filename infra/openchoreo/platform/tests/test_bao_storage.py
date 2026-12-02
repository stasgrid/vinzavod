"""Public CLI contracts; Docker fixtures contain synthetic secrets only."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[1]
IMAGE = 'quay.io/openbao/openbao@sha256:87d715029a47328172774638cabfeb04d5b356678d660621b796b6a671f93581'


def cli(module, *args, env=None, timeout=120):
    return subprocess.run([sys.executable, '-m', 'deploy.' + module, *map(str, args)],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)


@pytest.mark.parametrize('state', ['uninitialized', 'sealed', 'unsealed', 'unavailable'])
def test_unseal_fail_closed_and_no_material_in_arguments_or_output(tmp_path, state):
    key = tmp_path / 'keys.json'
    material = {'unseal_keys_b64': ['synthetic-share'], 'root_token': 'synthetic-root'}
    key.write_text(json.dumps(material)); key.chmod(0o600)
    original = key.read_bytes()
    fake = tmp_path / 'kubectl'
    fake.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
root = pathlib.Path(__file__).parent
assert args[:3] == ['--context', 'synthetic', 'exec']
assert 'init' not in args and 'rekey' not in args
assert not any('synthetic-share' in x or 'synthetic-root' in x for x in args)
state = os.environ['TEST_BAO_STATE']
if state == 'unavailable':
    print('private-boundary-error', file=sys.stderr); sys.exit(1)
if 'status' in args:
    sealed = state != 'unsealed' and not (root/'unsealed').exists()
    print(json.dumps({'initialized': state != 'uninitialized', 'sealed': sealed, 't': 1, 'n': 1}))
    sys.exit(2 if sealed else 0)
assert args[-5:] == ['bao', 'write', '-format=json', 'sys/unseal', '-']
assert '-i' in args
assert state == 'sealed'
assert json.load(sys.stdin) == {'key':'synthetic-share'}
(root/'unsealed').write_text('yes')
print(json.dumps({'data': {'sealed': False}}))
''')
    fake.chmod(0o700)
    result = cli('unseal', '--kubectl', fake, '--context', 'synthetic', '--key-file', key,
                 '--attempts', '2', '--retry-delay', '0',
                 env={**os.environ, 'TEST_BAO_STATE': state})
    assert result.returncode == (0 if state in ('sealed', 'unsealed') else 1), result.stderr
    assert key.read_bytes() == original
    assert 'synthetic-share' not in result.stdout + result.stderr
    assert 'synthetic-root' not in result.stdout + result.stderr
    assert 'private-boundary-error' not in result.stdout + result.stderr
    if state in ('sealed', 'unsealed'):
        assert json.loads(result.stdout) == {'initialized': True, 'sealed': False}
    else:
        assert ('uninitialized' if state == 'uninitialized' else 'unavailable') in result.stderr


@pytest.mark.parametrize('material', [None, [], {'unseal_keys_b64': []}])
def test_unseal_missing_or_malformed_material_is_never_replaced(tmp_path, material):
    key = tmp_path / 'keys.json'
    if material is not None:
        key.write_text(json.dumps(material))
    original = key.read_bytes() if key.exists() else None
    fake = tmp_path / 'kubectl'
    fake.write_text('''#!/usr/bin/env python3
import json, sys
assert 'status' in sys.argv
print(json.dumps({'initialized': True, 'sealed': True, 't': 2, 'n': 3}))
sys.exit(2)
''')
    fake.chmod(0o700)
    result = cli('unseal', '--kubectl', fake, '--key-file', key)
    assert result.returncode == 1 and 'Traceback' not in result.stderr
    assert (key.read_bytes() if key.exists() else None) == original


def docker(*args, data=None, ok=True):
    result = subprocess.run(['docker', *map(str, args)], input=data, text=True,
                            capture_output=True, timeout=60)
    if ok:
        assert result.returncode == 0, 'Synthetic Docker operation failed: ' + result.stderr
    return result


def bao(name, *args, token=None, data=None, ok=True):
    if token:
        return docker('exec', '-i', name, 'sh', '-c',
                      'IFS= read -r BAO_TOKEN; export BAO_TOKEN; exec bao "$@"',
                      'sh', *args, data=token + '\n' + (data or ''), ok=ok)
    return docker('exec', '-i', name, 'bao', *args, data=data, ok=ok)


@pytest.fixture
def file_store(tmp_path):
    source = tmp_path / 'source'; source.mkdir(mode=0o700)
    audit = tmp_path / 'audit'; audit.mkdir(mode=0o700)
    config = tmp_path / 'server.hcl'
    config.write_text('''disable_mlock = true
storage "file" {
  path = "/data"
}
listener "tcp" {
  address = "127.0.0.1:8200"
  tls_disable = true
}
api_addr = "http://127.0.0.1:8200"
audit "file" "file" {
  options {
    file_path = "/openbao/audit/audit.json"
  }
}
''')
    name = 'bao-synthetic-' + uuid.uuid4().hex
    docker('run', '-d', '--name', name, '--network', 'none', '--user', '1000:1000',
           '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--memory', '512m', '--cpus', '1',
           '--entrypoint', 'bao', '-e', 'BAO_ADDR=http://127.0.0.1:8200',
           '-v', f'{source}:/data:Z', '-v', f'{audit}:/openbao/audit:Z',
           '-v', f'{config}:/server.hcl:ro,Z', IMAGE, 'server', '-config=/server.hcl')
    try:
        for _ in range(50):
            result = bao(name, 'status', '-format=json', ok=False)
            if result.returncode == 2:
                break
            time.sleep(.1)
        assert result.returncode == 2, docker('logs', name).stdout + docker('logs', name).stderr
        keys = json.loads(bao(name, 'operator', 'init', '-key-shares=3', '-key-threshold=2', '-format=json').stdout)
        for share in keys['unseal_keys_b64'][:2]:
            bao(name, 'write', '-format=json', 'sys/unseal', '-', data=json.dumps({'key': share}))
        token = keys['root_token']
        bao(name, 'secrets', 'enable', '-path=secret', 'kv-v2', token=token)
        secret = {'data': {'password': 'synthetic-preserved-value'}}
        bao(name, 'write', 'secret/data/fixture', '-', token=token, data=json.dumps(secret))
        observed = json.loads(bao(name, 'read', '-format=json', 'secret/data/fixture', token=token).stdout)['data']
        assert observed['data'] == secret['data']
        policy = 'path "secret/data/fixture" { capabilities = ["read"] }'
        bao(name, 'write', 'sys/policies/acl/migration-test', '-', token=token, data=json.dumps({'policy': policy}))
        reads = [{'path': 'secret/data/fixture', 'data': observed}]
        for path in ('sys/auth', 'sys/policies/acl/migration-test', 'sys/audit'):
            reads.append({'path': path, 'data': json.loads(bao(name, 'read', '-format=json', path, token=token).stdout)['data']})
        cluster = json.loads(bao(name, 'status', '-format=json').stdout)['cluster_id']
        key_file = tmp_path / 'keys.json'; key_file.write_text(json.dumps(keys)); key_file.chmod(0o600)
        expected = tmp_path / 'expected.json'
        expected.write_text(json.dumps({'cluster_id': cluster, 'reads': reads}))
        expected.chmod(0o600)
        audit_config = tmp_path / 'audit.json'
        audit_config.write_text(json.dumps({'audit': [{'file': {'file': {'options': {'file_path': '/openbao/audit/audit.json'}}}}]}))
        docker('stop', '-t', '10', name)
        yield source, audit, key_file, expected, audit_config
    finally:
        docker('rm', '-f', name, ok=False)


def fingerprints(directory):
    return {str(p.relative_to(directory)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in directory.rglob('*') if p.is_file()}


def test_real_file_to_raft_restart_and_snapshot_restore(file_store, tmp_path):
    source, audit, keys, expected, audit_config = file_store
    before = fingerprints(source)
    destination = tmp_path / 'destination'
    result = cli('bao_storage', 'migrate', '--source', source, '--destination', destination)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['migrated'] is True
    logs = Path(json.loads(result.stdout)['log_directory'])
    assert logs.stat().st_mode & 0o777 == 0o700
    assert (logs / 'migration.log').stat().st_mode & 0o777 == 0o600
    assert fingerprints(source) == before
    assert (destination / 'raft/raft/raft.db').is_file()
    audit_size = (audit / 'audit.json').stat().st_size
    original_keys = keys.read_bytes()
    snapshot = tmp_path / 'snapshot.snap'
    mismatched = json.loads(expected.read_text())
    mismatched['reads'][0]['data']['data']['password'] = 'wrong-synthetic-value'
    wrong_expected = tmp_path / 'wrong-expected.json'; wrong_expected.write_text(json.dumps(mismatched))
    failed = cli('bao_storage', 'verify', '--directory', destination, '--key-file', keys,
                 '--expected-file', wrong_expected, '--audit-directory', audit, '--audit-config', audit_config,
                 '--restore-directory', tmp_path / 'not-restored', '--snapshot-file', tmp_path / 'not-published.snap')
    assert failed.returncode == 1 and 'mismatch' in failed.stderr
    assert not (tmp_path / 'not-published.snap').exists() and not (tmp_path / 'not-restored').exists()
    assert 'synthetic-preserved-value' not in failed.stdout + failed.stderr
    assert 'wrong-synthetic-value' not in failed.stdout + failed.stderr
    result = cli('bao_storage', 'verify', '--directory', destination, '--key-file', keys,
                 '--expected-file', expected, '--audit-directory', audit, '--audit-config', audit_config,
                 '--restore-directory', tmp_path / 'restored', '--snapshot-file', snapshot)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {'verified': True, 'matched_reads': 4, 'voters': 1,
                                      'restart_verified': True, 'snapshot_restore_verified': True}
    assert 'synthetic-preserved-value' not in result.stdout + result.stderr
    assert keys.read_bytes() == original_keys
    assert snapshot.stat().st_size > 0 and snapshot.stat().st_mode & 0o777 == 0o600
    assert (audit / 'audit.json').stat().st_size > audit_size
    assert fingerprints(source) == before


def test_verification_requires_explicit_audit_configuration(tmp_path):
    result = cli('bao_storage', 'verify', '--directory', tmp_path / 'source',
                 '--restore-directory', tmp_path / 'restored', '--snapshot-file', tmp_path / 'snapshot',
                 '--key-file', tmp_path / 'keys', '--expected-file', tmp_path / 'expected',
                 '--docker', tmp_path / 'must-not-run')
    assert result.returncode == 2 and '--audit-config' in result.stderr


def test_migration_timeout_cleans_up_without_claiming_completion(tmp_path):
    source = tmp_path / 'source'; source.mkdir(); (source / 'fixture').write_text('ciphertext')
    fake = tmp_path / 'docker'
    fake.write_text('''#!/usr/bin/env python3
import pathlib, sys, time
if sys.argv[1] == 'run': time.sleep(10)
if sys.argv[1] == 'rm': (pathlib.Path(__file__).parent/'removed').touch()
''')
    fake.chmod(0o700)
    result = cli('bao_storage', 'migrate', '--source', source, '--destination', tmp_path / 'dest',
                 '--docker', fake, '--timeout', 1)
    assert result.returncode == 1 and 'interrupted' in result.stderr
    assert (tmp_path / 'removed').exists()
    assert (source / 'fixture').read_text() == 'ciphertext'


def test_verification_refuses_force_killed_canary_before_copy(tmp_path):
    directory = tmp_path / 'raft'; (directory / 'raft/raft').mkdir(parents=True)
    (directory / 'raft/raft/raft.db').write_text('synthetic')
    (directory / 'raft/vault.db').write_text('synthetic')
    keys = tmp_path / 'keys.json'; keys.write_text(json.dumps({'unseal_keys_b64': ['synthetic'], 'root_token': 'synthetic'}))
    expected = tmp_path / 'expected.json'; expected.write_text(json.dumps({'cluster_id': 'synthetic', 'reads': [{'path': 'sys/audit', 'data': {}}]}))
    audit = tmp_path / 'audit.json'; audit.write_text('{"audit": []}')
    fake = tmp_path / 'docker'
    fake.write_text('''#!/usr/bin/env python3
import json, sys
if sys.argv[1] == 'exec': print('{"initialized": false, "sealed": true}')
if sys.argv[1] == 'inspect': print('{"Running": false, "OOMKilled": false, "ExitCode": 137}')
''')
    fake.chmod(0o700)
    result = cli('bao_storage', 'verify', '--directory', directory, '--restore-directory', tmp_path / 'restored',
                 '--snapshot-file', tmp_path / 'snapshot', '--key-file', keys, '--expected-file', expected,
                 '--audit-config', audit, '--docker', fake)
    assert result.returncode == 1 and 'cleanly' in result.stderr
    assert not (tmp_path / 'restored').exists() and not (tmp_path / 'snapshot').exists()


@pytest.mark.parametrize('kind', ['same', 'nested', 'nonempty', 'symlink', 'missing-source'])
def test_migration_refuses_unsafe_paths_before_docker(tmp_path, kind):
    source = tmp_path / 'source'; source.mkdir(); (source / 'unchanged').write_text('fixture')
    destination = tmp_path / 'destination'
    if kind == 'same': destination = source
    if kind == 'nested': destination = source / 'nested'
    if kind == 'nonempty': destination.mkdir(); (destination / 'existing').write_text('keep')
    if kind == 'symlink': destination.symlink_to(source, target_is_directory=True)
    if kind == 'missing-source': source = tmp_path / 'missing'
    result = cli('bao_storage', 'migrate', '--source', source, '--destination', destination,
                 '--docker', tmp_path / 'must-not-run')
    assert result.returncode == 1 and 'unsafe' in result.stderr.lower()
    assert (tmp_path / 'source/unchanged').read_text() == 'fixture'


def test_migration_rejects_exit_zero_without_explicit_completion(tmp_path):
    source = tmp_path / 'source'; source.mkdir(); (source / 'fixture').write_text('ciphertext')
    fake = tmp_path / 'docker'
    fake.write_text('''#!/usr/bin/env python3
import pathlib, sys
args = sys.argv[1:]
if args[0] == 'run':
    assert args[args.index('--network') + 1] == 'none'
    assert args[args.index('--user') + 1] == '1000:1000'
    assert '-p' not in args and '--publish' not in args
    assert 'docker.sock' not in ' '.join(args)
    for item in args:
        if item.endswith(':/destination:Z'):
            path = pathlib.Path(item[:-len(':/destination:Z')]) / 'raft/raft'
            path.mkdir(parents=True); (path/'raft.db').write_text('incomplete')
    print('==> Migration shutdown triggered')
''')
    fake.chmod(0o700)
    result = cli('bao_storage', 'migrate', '--source', source, '--destination', tmp_path / 'dest', '--docker', fake)
    assert result.returncode == 1 and 'completion' in result.stderr.lower()
