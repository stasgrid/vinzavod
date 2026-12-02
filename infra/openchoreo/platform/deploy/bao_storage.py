"""Offline copied-store migration and isolated same-seal verification for OpenBao 2.5.1.

Only pass disposable, quiescent copies. Never pass a live PVC or original archive.
Verification writes a synthetic cubbyhole entry and restores a snapshot into a
second copy. Keys, tokens and expected read values never enter process arguments.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

IMAGE = 'quay.io/openbao/openbao@sha256:87d715029a47328172774638cabfeb04d5b356678d660621b796b6a671f93581'
ROOT = Path(__file__).resolve().parents[1]
COMPLETE = 'Success! All of the keys have been migrated.'


def safe_path(value):
    path = Path(value).absolute()
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise RuntimeError('Unsafe path: symlinks are not allowed')
    path = path.resolve()
    if path == Path('/') or path.is_relative_to(ROOT) or ':' in str(path):
        raise RuntimeError('Unsafe path: use a dedicated directory outside the repository')
    return path


def separate(*paths):
    for i, path in enumerate(paths):
        for other in paths[i + 1:]:
            if path.is_relative_to(other) or other.is_relative_to(path):
                raise RuntimeError('Unsafe overlapping paths')


def existing_tree(value):
    path = safe_path(value)
    if not path.is_dir() or not any(path.iterdir()):
        raise RuntimeError('Unsafe source: an existing nonempty copied directory is required')
    for item in path.rglob('*'):
        if item.is_symlink() or not (item.is_file() or item.is_dir()):
            raise RuntimeError('Unsafe source: special files and symlinks are not allowed')
    return path


def empty_target(value):
    path = safe_path(value)
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise RuntimeError('Unsafe destination: a new or empty directory is required')
    if not path.parent.is_dir():
        raise RuntimeError('Unsafe destination: parent must already exist')
    return path


def private_file(path, content):
    with open(path, 'x', opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
        stream.write(content)


def workspace():
    path = Path(tempfile.mkdtemp(prefix='bao-storage-', dir='/tmp'))
    print('Private workspace: ' + str(path), file=sys.stderr)
    return path


def run(docker, args, *, data=None, timeout=30, check=True, output=None):
    result = subprocess.run([str(docker), *map(str, args)], input=data, text=True,
                            stdout=output or subprocess.PIPE,
                            stderr=subprocess.STDOUT if output else subprocess.PIPE, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError('OpenBao container operation failed; inspect private workspace logs')
    return result


def options(name):
    return ['run', '--pull=never', '--name', name, '--network', 'none', '--user', '1000:1000',
            '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
            '--memory', '512m', '--memory-swap', '512m', '--cpus', '1', '--pids-limit', '128',
            '--tmpfs', '/tmp:rw,noexec,nosuid,size=64m', '--log-driver', 'none',
            '-e', 'BAO_ADDR=http://127.0.0.1:8200']


def remove(docker, name):
    run(docker, ['rm', '-f', name], check=False)


def require_raft(directory):
    if not all((directory / p).is_file() and (directory / p).stat().st_size > 0
               for p in ('raft/raft/raft.db', 'raft/vault.db')):
        raise RuntimeError('Migration has no complete expected Raft storage files')


def migrate(args):
    source = existing_tree(args.source)
    destination = empty_target(args.destination)
    separate(source, destination)
    destination.mkdir(mode=0o700, exist_ok=True)
    (destination / 'raft').mkdir(mode=0o700)
    work = workspace()
    private_file(work / 'migrate.hcl', '''storage_source "file" {
  path = "/source"
}
storage_destination "raft" {
  path = "/destination/raft"
  node_id = %s
}
cluster_addr = "https://127.0.0.1:8201"
''' % json.dumps(args.node_id))
    name = 'bao-migrate-' + uuid.uuid4().hex
    private_file(work / 'migration.log', '')
    try:
        with (work / 'migration.log').open('w') as log:
            result = run(args.docker, options(name) + [
                '--entrypoint', 'bao', '-v', f'{source}:/source:Z',
                '-v', f'{destination}:/destination:Z', '-v', f'{work}:/work:ro,Z',
                args.image, 'operator', 'migrate', '-config=/work/migrate.hcl',
                '-max-parallel=1', '-log-level=warn'], timeout=args.timeout, check=False, output=log)
        lines = (work / 'migration.log').read_text().splitlines()
        if result.returncode or COMPLETE not in lines or any('shutdown triggered' in s.lower() for s in lines):
            raise RuntimeError('Migration completion not proven; discard partial destination and inspect private logs')
        require_raft(destination)
    finally:
        remove(args.docker, name)
    return {'migrated': True, 'log_directory': str(work)}


class Canary:
    """One isolated container, with lifecycle and secret transport owned here."""

    def __init__(self, args, directory, work, audit):
        self.args, self.directory, self.work, self.audit = args, directory, work, audit
        self.name = 'bao-canary-' + uuid.uuid4().hex
        self.started = False

    def start(self):
        mounts = ['-v', f'{self.directory}:/data:Z', '-v', f'{self.work}:/work:Z']
        if self.audit:
            mounts += ['-v', f'{self.audit}:/openbao/audit:Z']
        self.started = True
        run(self.args.docker, options(self.name) + ['-d', '--entrypoint', 'sh', *mounts,
            self.args.image, '-c', 'exec bao server -config=/work/server.json -log-level=warn >>/work/server.log 2>&1'])

    def stop(self):
        if self.started:
            try:
                run(self.args.docker, ['stop', '-t', '10', self.name], timeout=20)
                state = json.loads(run(self.args.docker, ['inspect', '--format', '{{json .State}}', self.name]).stdout)
                if state.get('Running') is not False or state.get('OOMKilled') is not False or state.get('ExitCode') != 0:
                    raise RuntimeError('Canary did not stop cleanly; refusing copy or verified snapshot')
            finally:
                remove(self.args.docker, self.name)
                self.started = False

    def command(self, *args, token=None, payload=None, check=True):
        command = ['exec', '-i', self.name]
        data = json.dumps(payload) if payload is not None else ''
        if token:
            command += ['sh', '-c', 'IFS= read -r BAO_TOKEN; export BAO_TOKEN; exec bao "$@"', 'sh']
            data = token + '\n' + data
        else:
            command += ['bao']
        return run(self.args.docker, command + list(args), data=data, check=check, timeout=15)

    def status(self):
        for _ in range(50):
            result = self.command('status', '-format=json', check=False)
            try:
                value = json.loads(result.stdout)
                if result.returncode in (0, 2) and isinstance(value.get('initialized'), bool):
                    if value['initialized'] is not True:
                        raise RuntimeError('Canary is uninitialized; refusing initialization')
                    return value
            except (ValueError, AttributeError):
                pass
            time.sleep(.2)
        raise RuntimeError('Canary status unavailable')

    def unlock(self, material):
        state = self.status()
        if state.get('sealed') is True:
            for share in material['unseal_keys_b64']:
                self.command('write', '-format=json', 'sys/unseal', '-', payload={'key': share})
                state = self.status()
                if state.get('sealed') is False:
                    break
        if state.get('sealed') is not False:
            raise RuntimeError('Canary remains sealed with original material')
        # Raft unseal can precede leader election/API readiness.
        for _ in range(50):
            result = self.command('token', 'lookup', '-format=json', token=material['root_token'], check=False)
            if not result.returncode:
                if 'root' not in json.loads(result.stdout)['data']['policies']:
                    raise RuntimeError('Original root token required for verification')
                return self.status()
            time.sleep(.2)
        raise RuntimeError('Original root token unavailable or invalid')

    def read(self, path, token):
        return json.loads(self.command('read', '-format=json', path, token=token).stdout)['data']


def audit_configuration(args):
    config = json.loads(safe_path(args.audit_config).read_text())
    if set(config) != {'audit'} or not isinstance(config['audit'], list):
        raise RuntimeError('Audit configuration must contain only an explicit audit list')
    if not config['audit']:
        if args.audit_directory:
            raise RuntimeError('Audit directory supplied without audit devices')
        return config, None, []
    if not args.audit_directory:
        raise RuntimeError('Existing copied audit directory required')
    directory = existing_tree(args.audit_directory)
    files = []
    for stanza in config['audit']:
        if set(stanza) != {'file'} or not isinstance(stanza['file'], dict):
            raise RuntimeError('Isolated verification supports file audit devices only')
        for device in stanza['file'].values():
            # HCL's JSON decoder otherwise flattens a lone options object into
            # extra block labels; a scalar keeps the two audit labels intact.
            device.setdefault('description', '')
            file_path = Path(device['options']['file_path'])
            if '..' in file_path.parts or not file_path.is_relative_to('/openbao/audit'):
                raise RuntimeError('Audit file must be beneath /openbao/audit')
            path = directory / file_path.relative_to('/openbao/audit')
            if not path.is_file():
                raise RuntimeError('Existing copied audit file required')
            files.append(path)
    return config, directory, files


def verify(args):
    directory = existing_tree(args.directory)
    require_raft(directory)
    restored = empty_target(args.restore_directory)
    snapshot = safe_path(args.snapshot_file)
    if snapshot.exists() or not snapshot.parent.is_dir():
        raise RuntimeError('Unsafe snapshot destination: existing parent and new file required')
    material = json.loads(safe_path(args.key_file).read_text())
    if 'unseal_keys_b64' not in material and 'unseal_keys_hex' in material:
        material['unseal_keys_b64'] = material['unseal_keys_hex']
    if (not isinstance(material.get('unseal_keys_b64'), list) or not material['unseal_keys_b64']
            or not all(isinstance(k, str) and k for k in material['unseal_keys_b64'])
            or not isinstance(material.get('root_token'), str) or not material['root_token']
            or '\n' in material['root_token'] or '\r' in material['root_token']):
        raise RuntimeError('Existing Shamir shares and root token are required')
    expected = json.loads(safe_path(args.expected_file).read_text())
    if not expected.get('cluster_id') or not expected.get('reads'):
        raise RuntimeError('Expected cluster_id and nonempty reads are required')
    for item in expected['reads']:
        if not isinstance(item.get('path'), str) or not re.fullmatch(r'[A-Za-z0-9_./-]+', item['path']) or item['path'].startswith('-') or 'data' not in item:
            raise RuntimeError('Invalid expected read')
    if not any(item['path'] == 'sys/audit' for item in expected['reads']):
        raise RuntimeError('Expected reads must include original sys/audit metadata')
    audit_config, audit, audit_files = audit_configuration(args)
    separate(directory, restored, snapshot, *([audit] if audit else []))
    audit_sizes = {p: p.stat().st_size for p in audit_files}
    work = workspace()
    config = {'storage': {'raft': {'path': '/data/raft', 'node_id': args.node_id}},
              'listener': {'tcp': {'address': '127.0.0.1:8200', 'cluster_address': '127.0.0.1:8201', 'tls_disable': True}},
              'api_addr': 'http://127.0.0.1:8200', 'cluster_addr': 'https://127.0.0.1:8201', **audit_config}
    private_file(work / 'server.json', json.dumps(config))
    private_file(work / 'server.log', '')
    token = material['root_token']
    probe = 'cubbyhole/migration-check-' + uuid.uuid4().hex
    probe_value = {'value': uuid.uuid4().hex}

    def check(canary):
        state = canary.unlock(material)
        if state.get('cluster_id') != expected['cluster_id']:
            raise RuntimeError('Original cluster identity mismatch')
        peers = json.loads(canary.command('operator', 'raft', 'list-peers', '-format=json', token=token).stdout)['data']['config']['servers']
        if len(peers) != 1 or peers[0].get('node_id') != args.node_id or peers[0].get('voter') is not True or peers[0].get('leader') is not True:
            raise RuntimeError('Expected exactly one original Raft voter/leader')
        for item in expected['reads']:
            if canary.read(item['path'], token) != item['data']:
                raise RuntimeError('Expected secret or metadata mismatch')

    canary = Canary(args, directory, work, audit)
    try:
        canary.start()
        check(canary)
        canary.command('write', probe, '-', token=token, payload=probe_value)
        canary.stop()
        canary.start()
        check(canary)
        if canary.read(probe, token) != probe_value:
            raise RuntimeError('Restart persistence check failed')
        canary.command('operator', 'raft', 'snapshot', 'save', '/work/snapshot.snap', token=token)
        canary.command('delete', probe, token=token)
        if canary.command('read', '-format=json', probe, token=token, check=False).returncode != 2:
            raise RuntimeError('Snapshot negative-control deletion failed')
    finally:
        canary.stop()
    # Copy only after a clean stop. Restore has the original seal and is never initialized.
    shutil.copytree(directory, restored, dirs_exist_ok=True)
    canary = Canary(args, restored, work, audit)
    try:
        canary.start()
        check(canary)
        if canary.command('read', '-format=json', probe, token=token, check=False).returncode != 2:
            raise RuntimeError('Snapshot negative-control deletion failed')
        canary.command('operator', 'raft', 'snapshot', 'restore', '/work/snapshot.snap', token=token)
        # The restore API schedules asynchronous application; wait for restored content.
        for _ in range(50):
            result = canary.command('read', '-format=json', probe, token=token, check=False)
            if not result.returncode and json.loads(result.stdout).get('data') == probe_value:
                break
            state = canary.status()
            if state.get('sealed'):
                canary.unlock(material)
            time.sleep(.2)
        else:
            raise RuntimeError('Snapshot restore persistence check failed')
        canary.stop()
        canary.start()
        check(canary)
        if canary.read(probe, token) != probe_value:
            raise RuntimeError('Restored snapshot failed restart verification')
        canary.command('delete', probe, token=token)
    finally:
        canary.stop()
    if any(p.stat().st_size <= size for p, size in audit_sizes.items()):
        raise RuntimeError('Preserved audit file did not grow')
    with (work / 'snapshot.snap').open('rb') as source:
        with open(snapshot, 'xb', opener=lambda name, flags: os.open(name, flags, 0o600)) as target:
            shutil.copyfileobj(source, target)
    return {'verified': True, 'matched_reads': len(expected['reads']), 'voters': 1,
            'restart_verified': True, 'snapshot_restore_verified': True}


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    migration = commands.add_parser('migrate')
    migration.add_argument('--source', type=Path, required=True)
    migration.add_argument('--destination', type=Path, required=True)
    migration.add_argument('--timeout', type=int, default=600)
    verification = commands.add_parser('verify')
    for name in ('directory', 'restore-directory', 'snapshot-file', 'key-file', 'expected-file'):
        verification.add_argument('--' + name, type=Path, required=True)
    verification.add_argument('--audit-directory', type=Path)
    verification.add_argument('--audit-config', type=Path, required=True)
    for command in (migration, verification):
        command.add_argument('--image', default=IMAGE)
        command.add_argument('--docker', default='docker')
        command.add_argument('--node-id', default='openbao-0')
    args = parser.parse_args()
    if args.image != IMAGE:
        parser.error('Only the verified official OpenBao 2.5.1 digest is supported')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', args.node_id):
        parser.error('Invalid node-id')
    if args.command == 'migrate' and not 1 <= args.timeout <= 3600:
        parser.error('timeout must be 1..3600 seconds')
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        print(json.dumps(migrate(args) if args.command == 'migrate' else verify(args)))
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError, KeyboardInterrupt):
        print('OpenBao storage operation failed or interrupted; partial output is not verified', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
