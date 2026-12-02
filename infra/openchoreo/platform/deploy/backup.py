"""Create private, local database/artifact backups without printing credential values."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess

from deploy.apply import ROOT, INSTALL, KUBECTL, get


def snapshot(output_root=None):
    os.umask(0o077)
    runtime = json.loads((ROOT / 'generated/runtime.json').read_text())
    backup_root = Path(output_root) if output_root else INSTALL / 'backups'
    backup_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = backup_root / ('ai-platform-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    destination.mkdir(mode=0o700)
    ai, ml = runtime['namespaces']['ai-lab'], runtime['namespaces']['ml-lab']
    database = next(x['metadata']['name'] for x in get('pods', namespace=ai)['items'] if x['metadata'].get('labels', {}).get('app.kubernetes.io/name') == 'vector-database')
    tracker = next(x['metadata']['name'] for x in get('pods', namespace=ml)['items'] if x['metadata'].get('labels', {}).get('openchoreo.dev/component') == 'mlflow' and x['status']['phase'] == 'Running')
    for name in ('workbench', 'mlflow', 'mlflow_auth'):
        with (destination / (name + '.dump')).open('wb') as file:
            subprocess.run(KUBECTL + ['exec', '-n', ai, database, '--', 'pg_dump', '-U', 'postgres', '-Fc', name], stdout=file, check=True)
    with (destination / 'roles.sql').open('wb') as file:
        subprocess.run(KUBECTL + ['exec', '-n', ai, database, '--', 'pg_dumpall', '-U', 'postgres', '--globals-only'], stdout=file, check=True)
    with (destination / 'artifacts.tar.gz').open('wb') as file:
        subprocess.run(KUBECTL + ['exec', '-n', ml, tracker, '--', 'tar', '-czf', '-', '-C', '/mlartifacts', '.'], stdout=file, check=True)
    # Backups are point-in-time DB snapshots; artifact writes must be quiescent for
    # a fully consistent multi-store recovery. Never copy live PGDATA files.
    (destination / 'manifest.json').write_text(json.dumps({'created_at': datetime.now(timezone.utc).isoformat(), 'runtime': runtime,
        'databases': ['workbench', 'mlflow', 'mlflow_auth'], 'artifacts': 'artifacts.tar.gz',
        'consistency': 'Stop training and document writes for a coherent multi-store recovery point; independent PostgreSQL dumps are transaction-consistent.',
        'credentials': 'Required separately: ~/openchoreo/private; never publish role hashes or dumps.'}, indent=2) + '\n')
    for file in destination.iterdir():
        file.chmod(0o600)
    print('Private local backup created:', destination)
    return destination


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output-root')
    snapshot(parser.parse_args().output_root)
