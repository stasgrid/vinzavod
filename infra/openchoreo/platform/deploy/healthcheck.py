"""Private local health/alerts, safe recovery, and explicit user-unit installation.

Exit zero means local workloads are healthy (or owned maintenance is active).
Backup age/off-machine protection are reported separately as resilience status.
No external alert or upload destination is assumed or contacted.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

from deploy.recovery import (Settings, atomic_json, digest, private_json,
                             recovery_lock, resume_operation, run,
                             sync_directory, workloads_ready)

HOSTS = ('platform.localhost', 'console.platform.localhost', 'id.platform.localhost',
         'mlflow.platform.localhost', 'api.platform.localhost', 'observer.platform.localhost')


def https_status(settings, url):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.username or parsed.password or not parsed.hostname:
        raise ValueError('Health endpoints must be credential-free HTTPS URLs')
    args = [settings.executables['curl'], '--disable', '--noproxy', '*', '--proto', '=https',
            '--tlsv1.2', '--cacert', str(settings.private/'edge/ca.crt'),
            '--max-time', '10', '--silent', '--show-error', '--output', '/dev/null',
            '--write-out', '%{http_code}']
    # Public aliases intentionally terminate on the local restricted edge.
    if parsed.hostname in HOSTS:
        args += ['--resolve', parsed.hostname+':'+str(parsed.port or 443)+':127.0.0.1']
    return int(run(args+[url], text=True, timeout=12).stdout)


def certificate_expiry(settings):
    days = settings.health.get('certificate_warning_days', 7)
    if not isinstance(days, (int, float)) or days < 0: raise ValueError('Invalid certificate warning period')
    for name in ('server.crt','ca.crt'):
        run([settings.executables['openssl'],'x509','-checkend',str(int(days*86400)),
             '-noout','-in',settings.private/'edge'/name])


def host_disk(settings):
    if shutil.disk_usage(settings.install).free < settings.health.get('min_disk_bytes',20*1024**3):
        raise RuntimeError('Host disk below operating reserve')


def host_memory(settings):
    values = dict(line.split(':',1) for line in Path('/proc/meminfo').read_text().splitlines())
    available = int(values['MemAvailable'].split()[0])*1024
    if available < settings.health.get('min_memory_bytes',512*1024**2):
        raise RuntimeError('Host available memory below operating reserve')


def recent_backup(settings):
    state = private_json(settings.private/'last-recovery.json')
    timestamp = datetime.fromisoformat(state['verified_at'])
    age = (datetime.now(timezone.utc)-timestamp).total_seconds()
    if not 0 <= age <= settings.health.get('max_backup_age_hours',36)*3600:
        raise RuntimeError('Verified backup is stale')
    archive = Path(state['archive'])
    inventory = private_json(settings.private/'recovery-inventory.json')
    if (inventory.get('format') != 'ai-forge-verified-backups-v1'
            or not any(e.get('archive')==str(archive) and e.get('sha256')==state.get('sha256')
                       and e.get('operation')==state.get('operation') for e in inventory['backups'])
            or archive.is_symlink() or not archive.is_file()
            or archive.parent.resolve() != (settings.install/'backups').resolve()
            or state.get('sqlite_integrity_checks',0) < 5 or digest(archive) != state['sha256']):
        raise RuntimeError('Verified backup ownership or ciphertext changed')


def check(settings):
    checks = {}
    workload_details = {}
    def observe(name, callback):
        try:
            callback(); checks[name]='ok'
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
            # External errors and private paths are intentionally absent from status/logs.
            checks[name]='failed'
    # Keep this lock through probes: no backup can stop workloads under the health check.
    try:
        with recovery_lock(settings):
            observe('resume', lambda:resume_operation(settings))
            observe('certificate_expiry', lambda:certificate_expiry(settings))
            def probe_https():
                urls = settings.health.get('https_urls',[f'https://{host}:18443/__healthz' for host in HOSTS])
                if not urls or any(https_status(settings,url) != 200 for url in urls):
                    raise RuntimeError('Trusted HTTPS health endpoint failed')
            observe('https',probe_https)
            def probe_denial():
                urls = settings.health.get('denied_urls',[
                    'https://platform.localhost:18443/api/documents',
                    'https://mlflow.platform.localhost:18443/api/2.0/mlflow/experiments/search'])
                if not urls or any(https_status(settings,url) not in (401,403) for url in urls):
                    raise RuntimeError('Unauthenticated API access was not denied')
            observe('unauthenticated_api',probe_denial)
            observe('workloads',lambda:workload_details.update(workloads_ready(settings)))
            observe('host_disk',lambda:host_disk(settings))
            observe('host_memory',lambda:host_memory(settings))
            observe('backup',lambda:recent_backup(settings))
    except RuntimeError as error:
        if str(error) == 'Another recovery operation is active':
            # No speculative restart during another operator's maintenance.
            checks['resume']='busy'
        else:
            checks['resume']='failed'
    checks['off_machine']='unconfigured/unverified'
    local_failures = [name for name,result in checks.items() if result=='failed' and name!='backup']
    resilience_failures = ['off_machine']+(['backup'] if checks.get('backup')=='failed' else [])
    status = {'checked_at':datetime.now(timezone.utc).isoformat(),
              'local':'failed' if local_failures else 'maintenance' if checks.get('resume')=='busy' else 'healthy',
              'resilience':'degraded','off_machine':'unconfigured/unverified','checks':checks,
              'workload_details':workload_details}
    atomic_json(settings.private/'health-status.json',status)
    atomic_json(settings.private/'health-alert.json',{
        'checked_at':status['checked_at'],'delivery':'local only',
        'local_failures':local_failures,'resilience_failures':resilience_failures})
    print(json.dumps(status))
    return 1 if local_failures else 0


def unit_argument(value):
    """systemd ExecStart argument syntax (not a shell), with literal $ and %."""
    return '"'+str(value).replace('\\','\\\\').replace('"','\\"').replace('%','%%').replace('$','$$')+'"'


def install_systemd(settings, output):
    """Render absolute paths; installation never reloads/enables a live timer."""
    output = output.expanduser().resolve()
    output.mkdir(mode=0o700,parents=True,exist_ok=True)
    logs = settings.private/'logs'; logs.mkdir(mode=0o700,parents=True,exist_ok=True)
    logs.chmod(0o700)
    for name in ('backup','health','tls-renew'):
        file=logs/(name+'.log')
        fd=os.open(file,os.O_CREAT|os.O_WRONLY|os.O_NOFOLLOW,0o600);os.close(fd);file.chmod(0o600)
    config = ['--config',str(settings.config)] if settings.config else []
    commands = {
        'BACKUP': [sys.executable,'-m','deploy.recovery',*config,'snapshot'],
        'HEALTH': [sys.executable,'-m','deploy.healthcheck',*config,'check'],
        'RENEW': [sys.executable,'-m','deploy.healthcheck',*config,'renew-edge']}
    tokens = {'@@ROOT@@':str(settings.root).replace('%','%%'),'@@LOGS@@':str(logs).replace('%','%%')}
    tokens.update({'@@'+key+'@@':' '.join(map(unit_argument,value)) for key,value in commands.items()})
    installed=[]
    for template in sorted((Path(__file__).resolve().parents[1]/'ops').iterdir()):
        if template.suffix not in ('.service','.timer'):continue
        content=template.read_text()
        for token,value in tokens.items():content=content.replace(token,value)
        if '@@' in content:raise RuntimeError('Unresolved systemd installation path')
        fd, temporary=tempfile.mkstemp(prefix='.'+template.name+'-',dir=output)
        try:
            with os.fdopen(fd,'w') as file:
                file.write(content);file.flush();os.fsync(file.fileno())
            os.replace(temporary,output/template.name)
        finally:Path(temporary).unlink(missing_ok=True)
        installed.append(template.name)
    sync_directory(output)
    print(json.dumps({'installed':installed,'enabled':False,'retention':settings.retention}))
    return 0


def renew_edge(settings):
    with recovery_lock(settings):
        if settings.journal.exists() or settings.maintenance.exists():
            raise RuntimeError('Maintenance active; certificate renewal deferred')
        run([sys.executable,'-m','deploy.internal','start-edge'],cwd=settings.root,timeout=240)
    print(json.dumps({'certificate_renewal':'checked'}))
    return 0


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path)
    sub=parser.add_subparsers(dest='phase',required=True)
    sub.add_parser('check');sub.add_parser('renew-edge')
    install=sub.add_parser('install-systemd')
    install.add_argument('--output-dir',type=Path,default=Path.home()/'.config/systemd/user')
    args=parser.parse_args()
    try:
        settings=Settings(args.config)
        if args.phase=='check':return check(settings)
        if args.phase=='install-systemd':return install_systemd(settings,args.output_dir)
        return renew_edge(settings)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError):
        print(json.dumps({'operation':'failed','detail':'Check private status and operator configuration'}))
        return 1


if __name__=='__main__':sys.exit(main())
