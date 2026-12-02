"""Authenticated, bounded recovery packages and single-host cold maintenance backups.

Install age and age-keygen at ~/.local/bin from the pinned official Linux amd64
release below, verifying SHA-256 BEFORE extraction/execution. Verify its matching
.tar.gz.proof using the publisher's versioned Sigsum instructions as well:
https://github.com/FiloSottile/age/blob/v1.3.2/SIGSUM.md
Do not use a moving latest release. Keep the recovery identity outside backup
inputs and escrow a separate offline copy; local ciphertext/key copies do not
provide machine-loss recovery. Existing verified metadata is not remote custody.

Operator JSON (--config before the subcommand) may set absolute private/install/
root/runtime paths, context, executables, retention (>=3), min_free_bytes,
ready_timeout (0..900 seconds), stop_timeout (0..180 seconds),
poll_interval (0..10 seconds), and health limits. Limits exclude zero.
Omitting --config uses this checkout, its sibling private/, and fixed cluster.
"""
import argparse
from datetime import datetime, timezone
from contextlib import contextmanager
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
import tempfile
import time
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT.parent
PRIVATE = INSTALL / "private"

AGE=Path.home()/'.local/bin/age'
KEYGEN=Path.home()/'.local/bin/age-keygen'
AGE_VERSION='v1.3.2'
AGE_DOWNLOAD='https://github.com/FiloSottile/age/releases/download/v1.3.2/age-v1.3.2-linux-amd64.tar.gz'
AGE_DOWNLOAD_SHA256='cbe24006683f8eb669266162894b9a522a1af52f2665fbc63a4bb032ed26ac10'
MAX_UNPACKED=40*1024**3


def run(args, **kwargs):
    kwargs.setdefault('timeout', 30)
    return subprocess.run([str(x) for x in args],check=True,capture_output=True,**kwargs)


def digest(path):
    result=hashlib.sha256()
    with path.open('rb') as file:
        for block in iter(lambda:file.read(1024*1024),b''):result.update(block)
    return result.hexdigest()


def encrypt_package(source,recipient,output):
    os.umask(0o077)
    source=source.resolve();output=output.resolve()
    if output.is_relative_to(source) or output.exists():raise ValueError('Output must be new and outside source')
    files={}
    for path in sorted(source.rglob('*')):
        if path.is_symlink() or (not path.is_file() and not path.is_dir()):raise ValueError('Only ordinary recovery files are accepted')
        if path.is_file():files[str(path.relative_to(source))]={'sha256':digest(path),'size':path.stat().st_size,'mode':path.stat().st_mode&0o777}
    manifest={'format':'ai-forge-recovery-v1','created_at':datetime.now(timezone.utc).isoformat(),'files':files}
    output.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    partial=output.with_name(output.name+'.partial')
    if partial.exists():raise ValueError('Incomplete output already exists')
    process=subprocess.Popen([str(AGE),'-r',recipient,'-o',str(partial)],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=process.stdin,mode='w|gz',compresslevel=1) as archive:
            for relative in files:archive.add(source/relative,arcname='payload/'+relative,recursive=False)
            raw=json.dumps(manifest,sort_keys=True,indent=2).encode();info=tarfile.TarInfo('manifest.json');info.size=len(raw);info.mode=0o600
            archive.addfile(info,io.BytesIO(raw))
        process.stdin.close();process.stdin=None;_,error=process.communicate(timeout=600)
        if process.returncode:raise RuntimeError('Recovery encryption failed')
        partial.chmod(0o600);partial.replace(output)
        return manifest
    except BaseException:
        if process.poll() is None:process.kill()
        process.communicate();partial.unlink(missing_ok=True);raise


def verify_package(archive_path,identity,output,max_bytes=MAX_UNPACKED):
    os.umask(0o077)
    if output.exists():raise ValueError('Restore output already exists')
    output.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    working=Path(tempfile.mkdtemp(prefix='.restore-',dir=output.parent))
    process=subprocess.Popen([str(AGE),'-d','-i',str(identity),str(archive_path)],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        total=0;names=set()
        with tarfile.open(fileobj=process.stdout,mode='r|gz') as archive:
            for item in archive:
                path=PurePosixPath(item.name)
                if path.is_absolute() or '..' in path.parts or not item.isfile() or item.name in names:
                    raise ValueError('Unsafe archive entry')
                if item.name!='manifest.json' and (not path.parts or path.parts[0]!='payload'):
                    raise ValueError('Unexpected archive namespace')
                total+=item.size;names.add(item.name)
                if total>max_bytes or len(names)>200000:raise ValueError('Recovery archive exceeds budget')
                target=working.joinpath(*path.parts);target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                with target.open('xb') as file:shutil.copyfileobj(archive.extractfile(item),file,1024*1024)
                target.chmod(0o600)
        remainder=0
        while block:=process.stdout.read(1024*1024):
            remainder+=len(block)
            if remainder>1024*1024:raise ValueError('Unexpected recovery stream trailer')
        process.stdout.close();process.stdout=None;_,error=process.communicate(timeout=600)
        if process.returncode:raise RuntimeError('Recovery authentication failed')
        manifest=json.loads((working/'manifest.json').read_text())
        if manifest.get('format')!='ai-forge-recovery-v1':raise ValueError('Unsupported recovery format')
        expected={'manifest.json'}|{'payload/'+name for name in manifest['files']}
        if names!=expected:raise ValueError('Recovery inventory mismatch')
        for name,details in manifest['files'].items():
            target=working/'payload'/name
            if target.stat().st_size!=details['size'] or digest(target)!=details['sha256']:raise ValueError('Recovery integrity mismatch')
        working.replace(output)
        return manifest
    except BaseException:
        if process.poll() is None:process.kill()
        process.communicate();shutil.rmtree(working);raise


class Settings:
    """Explicit operator/test boundary; no environment can silently retarget recovery."""
    def __init__(self, config=None):
        data = json.loads(Path(config).read_text()) if config else {}
        self.config = Path(config).resolve() if config else None
        self.root = Path(data.get('root', ROOT)).resolve()
        self.install = Path(data.get('install', INSTALL)).resolve()
        self.private = Path(data.get('private', self.install / 'private')).resolve()
        self.runtime = Path(data.get('runtime', self.root / 'generated/runtime.json')).resolve()
        self.context = data.get('context', 'k3d-openchoreo')
        self.cluster = 'openchoreo'
        self.node = 'k3d-openchoreo-server-0'
        self.containers = [self.node, 'k3d-openchoreo-serverlb', 'ai-forge-edge']
        self.executables = {'kubectl': str(Path.home()/'.local/bin/kubectl'),
                            'k3d': str(Path.home()/'.local/bin/k3d'), 'docker': 'docker',
                            'git': 'git', 'age': str(AGE), 'keygen': str(KEYGEN),
                            'curl': 'curl', 'openssl': 'openssl'}
        self.executables.update(data.get('executables', {}))
        self.retention = data.get('retention', 3)
        self.min_free_bytes = data.get('min_free_bytes', 50*1024**3)
        self.ready_timeout = data.get('ready_timeout', 360)
        self.stop_timeout = data.get('stop_timeout', 180)
        self.lock_fd = None
        self.poll_interval = data.get('poll_interval', 2)
        self.health = data.get('health', {})
        if (not isinstance(self.retention, int) or self.retention < 3
                or not 0 < self.ready_timeout <= 900 or not 0 < self.poll_interval <= 10
                or not 0 < self.stop_timeout <= 180
                or self.min_free_bytes < 0):
            raise ValueError('Invalid recovery limits; retention must keep at least three')

    @property
    def kube(self):
        return [self.executables['kubectl'], '--context', self.context]

    @property
    def journal(self):
        return self.private / 'recovery-operation.json'

    @property
    def maintenance(self):
        return self.private / 'edge/maintenance.flag'


def atomic_json(path, value):
    """Durable private replace, including the parent directory for power loss."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as output:
            json.dump(value, output, indent=2); output.write('\n')
            output.flush(); os.fsync(output.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)


def private_json(path):
    metadata = path.lstat()
    if path.is_symlink() or not path.is_file() or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
        raise RuntimeError('Unsafe private recovery metadata')
    return json.loads(path.read_text())


@contextmanager
def recovery_lock(settings):
    settings.private.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = settings.private.stat()
    if metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
        raise RuntimeError('Recovery directory must be private to this user')
    lock_path = settings.private / 'recovery.lock'
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a') as lock:
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: raise RuntimeError('Another recovery operation is active') from None
        settings.lock_fd = lock.fileno()
        try: yield
        finally: settings.lock_fd = None


def cluster_action(settings, action, timeout):
    """A surviving stop/start child keeps the SAME flock after parent SIGKILL.

    pass_fds is atomic with subprocess creation; no PID lookup/reuse or separate
    lock acquisition window exists between the parent and this child lifetime.
    """
    if settings.lock_fd is None: raise RuntimeError('Recovery lock required for cluster action')
    return run([settings.executables['k3d'],'cluster',action,settings.cluster],
               timeout=timeout,pass_fds=(settings.lock_fd,))


def ensure_key(settings):
    identity = settings.private / 'recovery.agekey'
    if not identity.exists():
        run([settings.executables['keygen'], '-o', identity]); identity.chmod(0o600)
    private_json_check = identity.lstat()
    if identity.is_symlink() or private_json_check.st_mode & 0o077:
        raise RuntimeError('Recovery identity must be private')
    public = run([settings.executables['keygen'], '-y', identity], text=True).stdout.strip()
    return identity, public


def check_idle(settings):
    pods = json.loads(run(settings.kube + ['get','pods','-A','-o','json'], text=True).stdout)['items']
    active = [p for p in pods if p['metadata']['namespace'] == 'workflows-default'
              and p['status']['phase'] in ('Pending', 'Running')]
    if active: raise RuntimeError('Native workflow active; retry backup during maintenance')
    namespace = json.loads(settings.runtime.read_text())['namespaces']['ai-lab']
    databases = [p['metadata']['name'] for p in pods if p['metadata']['namespace'] == namespace
                 and p['metadata'].get('labels',{}).get('app.kubernetes.io/name') == 'vector-database']
    if len(databases) != 1: raise RuntimeError('Cannot establish application training state')
    count = run(settings.kube + ['exec','-n',namespace,databases[0],'--','psql','-U','postgres',
                                '-d','workbench','-Atc',"SELECT count(*) FROM jobs WHERE status IN ('queued','running')"], text=True).stdout.strip()
    if count != '0': raise RuntimeError('Application training active; retry backup during maintenance')


def cluster_identity(settings):
    configuration = json.loads(run(settings.kube + ['config','view','--minify','-o','json'], text=True).stdout)
    contexts = configuration['contexts']
    clusters = configuration['clusters']
    if len(contexts) != 1 or contexts[0]['name'] != settings.context or len(clusters) != 1:
        raise RuntimeError('Cannot establish recovery context identity')
    # Hash only context/endpoint identity; never persist kubeconfig users or credentials.
    binding = {'context': contexts[0], 'cluster': clusters[0]['name'],
               'server': clusters[0]['cluster']['server'], 'private': str(settings.private),
               'install': str(settings.install), 'root': str(settings.root)}
    inspected = json.loads(run([settings.executables['docker'],'inspect',*settings.containers], text=True).stdout)
    by_name = {item['Name'].lstrip('/'): item for item in inspected}
    if set(by_name) != set(settings.containers): raise RuntimeError('Missing recovery containers')
    return {'binding': hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest(),
            'containers': {name: by_name[name]['Id'] for name in settings.containers}}, by_name


def workloads_ready(settings):
    workloads = json.loads(run(settings.kube + ['get','deployments,statefulsets','-A','-o','json'], text=True).stdout)['items']
    names = {(w['metadata']['namespace'],w['metadata']['name']) for w in workloads}
    if not {('openbao','openbao'),('external-secrets','external-secrets')}.issubset(names):
        raise RuntimeError('Essential workloads missing')
    for item in workloads:
        desired = item.get('spec',{}).get('replicas',1)
        status = item.get('status',{})
        if (status.get('observedGeneration',0) < item['metadata']['generation']
                or status.get('readyReplicas',0) < desired or status.get('updatedReplicas',0) < desired
                or (item['kind'] == 'Deployment' and status.get('availableReplicas',0) < desired)
                or (item['kind'] == 'StatefulSet' and desired
                    and item.get('spec',{}).get('updateStrategy',{}).get('type','RollingUpdate') != 'OnDelete'
                    and status.get('currentRevision') != status.get('updateRevision'))):
            raise RuntimeError('Workloads have not reached current ready generation')
        if item['kind']=='StatefulSet' and item.get('spec',{}).get('updateStrategy',{}).get('type')=='OnDelete':
            pods = json.loads(run(settings.kube+['get','pods','-A','-o','json'],text=True).stdout)['items']
            uid = item['metadata'].get('uid')
            owned = [p for p in pods if p['metadata']['namespace']==item['metadata']['namespace']
                     and any(o.get('controller') is True and o.get('kind')=='StatefulSet'
                             and o.get('name')==item['metadata']['name'] and uid and o.get('uid')==uid
                             for o in p['metadata'].get('ownerReferences',[]))]
            start = item.get('spec',{}).get('ordinals',{}).get('start',0)
            expected = {item['metadata']['name']+'-'+str(i) for i in range(start,start+desired)}
            revision = status.get('updateRevision')
            if (len(owned)!=desired or {p['metadata']['name'] for p in owned}!=expected
                    or any(p['metadata'].get('deletionTimestamp') or p.get('status',{}).get('phase')!='Running'
                           or not revision or p['metadata'].get('labels',{}).get('controller-revision-hash')!=revision
                           or not any(c.get('type')=='Ready' and c.get('status')=='True'
                                      for c in p.get('status',{}).get('conditions',[])) for p in owned)):
                raise RuntimeError('OnDelete workload owned pods are not current and ready')
    services = json.loads(run(settings.kube + ['get','services','-A','-o','json'], text=True).stdout)['items']
    endpoints = json.loads(run(settings.kube + ['get','endpoints','-A','-o','json'], text=True).stdout)['items']
    available = {(e['metadata']['namespace'], e['metadata']['name']) for e in endpoints
                 if any(s.get('addresses') for s in e.get('subsets',[]))}
    selected = {(s['metadata']['namespace'], s['metadata']['name']) for s in services if s.get('spec',{}).get('selector')}
    # Discovery Services deliberately publish unready addresses; workload readiness
    # is checked above. Optional traffic roles must be explicitly named by operators.
    discovery = {(s['metadata']['namespace'],s['metadata']['name']) for s in services
                 if s.get('spec',{}).get('publishNotReadyAddresses') is True}
    configured_optional = settings.health.get('optional_services',[])
    if not isinstance(configured_optional,list) or any(not isinstance(s,str) or s.count('/')!=1 for s in configured_optional):
        raise ValueError('Optional services must be explicit namespace/name entries')
    optional = {tuple(name.split('/')) for name in configured_optional}
    required = (selected - discovery - optional) | {('openbao','openbao')}
    if not required.issubset(selected) or not required.issubset(available):
        raise RuntimeError('Essential services have no ready endpoints')
    secrets = json.loads(run(settings.kube + ['get','externalsecrets,clustersecretstores','-A','-o','json'], text=True).stdout)['items']
    if not secrets or any(not any(c['type']=='Ready' and c['status']=='True'
             and c.get('observedGeneration',s['metadata']['generation']) >= s['metadata']['generation']
             for c in s.get('status',{}).get('conditions',[])) for s in secrets):
        raise RuntimeError('External secret synchronization is not ready')
    return {'workloads':len(workloads), 'services':len(required), 'external_secrets':len(secrets),
            'discovery_services':len(selected & discovery),
            'optional_services_without_endpoints':len((selected & optional)-available)}


def wait_workloads(settings):
    deadline = time.monotonic() + settings.ready_timeout
    while True:
        try: return workloads_ready(settings)
        except (RuntimeError, subprocess.SubprocessError, ValueError, KeyError):
            if time.monotonic() >= deadline: raise RuntimeError('Readiness deadline exceeded; maintenance preserved') from None
            time.sleep(min(settings.poll_interval, max(0, deadline-time.monotonic())))


def resume_operation(settings):
    if not settings.journal.exists(): return {'resume':'not_needed'}
    journal = private_json(settings.journal)
    if (journal.get('format') != 'ai-forge-cold-operation-v1' or journal.get('uid') != os.getuid()
            or journal.get('phase') not in ('prepared','stopping','stopped','resuming')
            or not isinstance(journal.get('operation'), str) or len(journal['operation']) != 32
            or journal.get('initial_running') is not True):
        raise RuntimeError('Unrecognized recovery ownership journal; maintenance preserved')
    identity, containers = cluster_identity(settings)
    if journal['identity'] != identity:
        raise RuntimeError('Recovery context or container identity changed; maintenance preserved')
    if settings.maintenance.exists():
        flag = private_json(settings.maintenance)
        if flag != {'operation':journal['operation']}:
            raise RuntimeError('Maintenance flag ownership changed; journal preserved')
    else:
        atomic_json(settings.maintenance, {'operation':journal['operation']})
    if journal['phase'] == 'prepared' and not containers[settings.node]['State']['Running']:
        raise RuntimeError('Stop was not owned by recovery; journal preserved')
    if journal['phase']=='stopping' or journal.get('stop_completion')=='unknown':
        # A killed/timed-out client may leave an in-flight Docker stop RPC. A
        # running/Ready observation is not evidence that the stop has completed.
        # Require every target cluster container to be stopped twice before any
        # start, or preserve ownership for a later retry/operator diagnosis.
        def all_stopped(items):
            return all(not value['State']['Running'] for name,value in items.items() if name.startswith('k3d-'))
        if not all_stopped(containers):
            raise RuntimeError('Owned stop completion unconfirmed; maintenance preserved')
        time.sleep(settings.poll_interval)
        observed, confirmed = cluster_identity(settings)
        if observed!=journal['identity'] or not all_stopped(confirmed):
            raise RuntimeError('Owned stop completion unconfirmed; maintenance preserved')
        journal['stop_completion']='confirmed_stopped';journal['phase']='stopped'
        atomic_json(settings.journal,journal)
    if journal['phase'] != 'prepared':
        journal['phase'] = 'resuming'; atomic_json(settings.journal,journal)
        cluster_action(settings,'start',240)
    run(settings.kube + ['wait','--for=condition=Ready','node/'+settings.node,
                        '--timeout='+str(max(1,int(settings.ready_timeout)))+'s'], timeout=settings.ready_timeout+10)
    run([sys.executable,'-m','deploy.unseal','--kubectl',settings.executables['kubectl'],
         '--context',settings.context,'--key-file',settings.private/'openbao-init.json',
         '--attempts','60','--retry-delay','2'], cwd=settings.root, timeout=360)
    ready = wait_workloads(settings)
    settings.maintenance.unlink(); sync_directory(settings.maintenance.parent)
    settings.journal.unlink(); sync_directory(settings.journal.parent)
    return {'resume':'ready', **ready}


def validate_cold_contents(directory):
    """Check SQLite/WAL copies without materializing node's absolute symlinks."""
    import sqlite3
    checks=[]
    for name in ('server','storage'):
        extracted=directory/('check-'+name)
        if extracted.exists():shutil.rmtree(extracted)
        extracted.mkdir(mode=0o700)
        def ordinary(member,destination):
            if not (member.isfile() or member.isdir()):return None
            return tarfile.data_filter(member,destination)
        with tarfile.open(directory/'payload'/(name+'.tar')) as archive:
            archive.extractall(extracted,filter=ordinary)
        for file in extracted.rglob('*'):
            if file.is_file() and file.suffix in ('.db','.sqlite','.sqlite3'):
                with file.open('rb') as header:signature=header.read(16)
                if signature!=b'SQLite format 3\x00':continue
                connection=sqlite3.connect(file)
                try:
                    if connection.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise RuntimeError('Cold SQLite integrity check failed')
                    checks.append(str(file.relative_to(extracted)))
                finally:connection.close()
    if not any(name.endswith('state.db') for name in checks):raise RuntimeError('Kubernetes SQLite state not verified')
    if len(checks)<5:raise RuntimeError('Expected identity/catalog SQLite stores not found')
    return checks


def load_inventory(settings):
    path = settings.private/'recovery-inventory.json'
    inventory = private_json(path) if path.exists() else {'format':'ai-forge-verified-backups-v1','backups':[]}
    if inventory.get('format') != 'ai-forge-verified-backups-v1' or not isinstance(inventory.get('backups'), list):
        raise RuntimeError('Unknown backup inventory')
    try:
        for entry in inventory['backups']:
            if (not isinstance(entry['archive'],str) or not Path(entry['archive']).is_absolute()
                    or uuid.UUID(entry['operation']).hex != entry['operation']
                    or len(entry['sha256']) != 64 or any(c not in '0123456789abcdef' for c in entry['sha256'])
                    or entry['sqlite_integrity_checks'] < 5
                    or datetime.fromisoformat(entry['verified_at']).tzinfo is None):
                raise ValueError()
    except (KeyError,TypeError,ValueError,AttributeError):
        raise RuntimeError('Invalid verified backup ownership inventory') from None
    return inventory


def retain_verified(settings, inventory, protected):
    """Deletion requires private success inventory AND unchanged ciphertext hash."""
    backups = (settings.install / 'backups').resolve()
    owned = []
    for entry in inventory['backups']:
        path = Path(entry['archive'])
        if (path.parent.resolve() == backups and not path.is_symlink() and path.is_file()
                and entry.get('operation') and entry.get('sqlite_integrity_checks',0) >= 5
                and entry.get('sha256') == digest(path)):
            owned.append(entry)
    owned.sort(key=lambda e:e['verified_at'], reverse=True)
    removed = set()
    for entry in owned[settings.retention:]:
        if entry['archive'] in protected: continue
        Path(entry['archive']).unlink(); removed.add(entry['archive'])
    if removed: sync_directory(backups)
    inventory['backups'] = [e for e in inventory['backups'] if e['archive'] not in removed]
    atomic_json(settings.private/'recovery-inventory.json', inventory)


def cold_snapshot(settings):
    with recovery_lock(settings):
        if settings.journal.exists(): raise RuntimeError('Unfinished recovery journal; run resume first')
        if settings.maintenance.exists(): raise RuntimeError('Maintenance is already active; ownership unknown')
        inventory = load_inventory(settings)
        previous = private_json(settings.private/'last-recovery.json').get('archive') if (settings.private/'last-recovery.json').exists() else None
        if shutil.disk_usage(settings.install).free < settings.min_free_bytes:
            raise RuntimeError('Insufficient free disk budget for recovery staging')
        check_idle(settings)
        identity, containers = cluster_identity(settings)
        if not all(item['State']['Running'] for item in containers.values()):
            raise RuntimeError('Cluster is manually stopped; refusing cold maintenance')
        key, recipient = ensure_key(settings)
        parent = settings.private/'.backup-work'; parent.mkdir(mode=0o700,exist_ok=True)
        working = Path(tempfile.mkdtemp(prefix='cold-',dir=parent))
        verified = None
        started = time.monotonic()
        operation = uuid.uuid4().hex
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        destination = settings.install/'backups'/('internal-recovery-'+stamp+'-'+operation+'.tar.gz.age')
        journal = {'format':'ai-forge-cold-operation-v1','uid':os.getuid(),'operation':operation,
                   'identity':identity,'initial_running':True,'phase':'prepared',
                   'created_at':datetime.now(timezone.utc).isoformat()}
        try:
            atomic_json(settings.journal,journal)
            atomic_json(settings.maintenance, {'operation':operation})
            try:
                check_idle(settings)
                (working/'runtime.json').write_bytes(settings.runtime.read_bytes())
                (working/'container-inventory.json').write_bytes(run([settings.executables['docker'],'inspect',*settings.containers]).stdout)
                (working/'kubeconfig.yaml').write_bytes(run(settings.kube+['config','view','--minify','--flatten','--raw']).stdout)
                (working/'storage-inventory.json').write_bytes(run(settings.kube+['get','pv,pvc,statefulsets,deployments,configmaps','-A','-o','json']).stdout)
                run([settings.executables['git'],'bundle','create',working/'source.git.bundle','--all'],cwd=settings.root)
                shutil.copytree(settings.private,working/'private',symlinks=True,ignore=shutil.ignore_patterns(
                    '.backup-work','recovery.agekey','recovery.lock','recovery-operation.json','maintenance.flag','qa-*'))
                installation = working/'installation'; installation.mkdir(mode=0o700)
                for name in ('bootstrap-openbao.py','k3d-install.sh','network-policies.yaml','openbao-chart-values.yaml','k3d-config.upstream.yaml'):
                    if (settings.install/name).is_file(): shutil.copy2(settings.install/name,installation/name)
                journal['phase']='stopping'; atomic_json(settings.journal,journal)
                try:
                    cluster_action(settings,'stop',settings.stop_timeout)
                except subprocess.TimeoutExpired:
                    journal['stop_completion']='unknown';atomic_json(settings.journal,journal)
                    raise RuntimeError('Cold stop completion unknown; maintenance preserved') from None
                _, stopped = cluster_identity(settings)
                if stopped[settings.node]['State']['Running']:
                    raise RuntimeError('Cluster node did not stop; refusing copy')
                journal['phase']='stopped'; atomic_json(settings.journal,journal)
                for name,path in [('server','/var/lib/rancher/k3s/server'),('storage','/var/lib/rancher/k3s/storage'),('rancher-config','/etc/rancher')]:
                    with (working/(name+'.tar')).open('wb') as output:
                        subprocess.run([settings.executables['docker'],'cp',settings.node+':'+path,'-'],
                                       stdout=output,stderr=subprocess.PIPE,check=True,timeout=600)
                (working/'checkpoint.json').write_text(json.dumps({'created_at':stamp,'node_stopped':True,
                    'stores':['k3s-server-and-token','all-local-pvs','node-configuration','private-config','source'],
                    'age':AGE_VERSION})+'\n')
            finally:
                resume_operation(settings)
            encrypt_package(working,recipient,destination)
            verified = working.parent/('verify-'+operation)
            manifest = verify_package(destination,key,verified)
            sqlite_checks = validate_cold_contents(verified)
            state = {'verified_at':datetime.now(timezone.utc).isoformat(),'archive':str(destination),
                     'sha256':digest(destination),'encrypted_bytes':destination.stat().st_size,
                     'verified_files':len(manifest['files']),'seconds':round(time.monotonic()-started,2),
                     'off_machine':'unconfigured/unverified','node_cold_copy':True,
                     'sqlite_integrity_checks':len(sqlite_checks),'operation':operation,'retention':settings.retention}
            inventory['backups'].append(state)
            retain_verified(settings,inventory,{str(destination),previous})
            # Publish last-success only after encryption, authentication, SQLite and retention.
            atomic_json(settings.private/'last-recovery.json',state)
            print(json.dumps({k:v for k,v in state.items() if k not in ('archive','operation')}))
            return destination
        except BaseException:
            if settings.journal.exists():
                journal = private_json(settings.journal); journal['failed']=True
                atomic_json(settings.journal,journal)
            raise
        finally:
            shutil.rmtree(working,ignore_errors=True)
            if verified is not None: shutil.rmtree(verified,ignore_errors=True)


def main():
    os.umask(0o077)
    import signal
    def interrupted(signum,frame): raise KeyboardInterrupt('Recovery interrupted')
    signal.signal(signal.SIGTERM,interrupted)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,help='Operator JSON configuration (default: fixed checkout paths)')
    sub=parser.add_subparsers(dest='phase',required=True)
    encrypt=sub.add_parser('encrypt');encrypt.add_argument('--source',type=Path,required=True);encrypt.add_argument('--recipient',required=True);encrypt.add_argument('--output',type=Path,required=True)
    verify=sub.add_parser('verify');verify.add_argument('--archive',type=Path,required=True);verify.add_argument('--identity',type=Path,required=True);verify.add_argument('--output',type=Path,required=True)
    sub.add_parser('snapshot');sub.add_parser('resume')
    args=parser.parse_args()
    try:
        settings=Settings(args.config)
        global AGE
        AGE=Path(settings.executables['age'])
        if args.phase=='encrypt':result=encrypt_package(args.source,args.recipient,args.output);print('Encrypted recovery files:',len(result['files']))
        elif args.phase=='verify':result=verify_package(args.archive,args.identity,args.output);print('Authenticated recovery files:',len(result['files']))
        elif args.phase=='snapshot':cold_snapshot(settings)
        elif args.phase=='resume':
            with recovery_lock(settings): print(json.dumps(resume_operation(settings)))
    except (Exception, KeyboardInterrupt) as error:
        # Never serialize external stderr, secret JSON, key material or exception paths.
        message=str(error) if isinstance(error,RuntimeError) else 'operation did not complete'
        print('Recovery failed:',type(error).__name__,message)
        return 1
    return 0


if __name__=='__main__':sys.exit(main())
