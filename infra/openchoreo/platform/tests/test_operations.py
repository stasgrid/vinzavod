"""Operate only disposable clusters through fake external command executables."""
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tarfile

import pytest

ROOT = Path(__file__).resolve().parents[1]

FAKE = r'''#!/usr/bin/env python3
import json, os, pathlib, signal, sys
base=pathlib.Path(os.environ['OPERATIONS_FIXTURE']); args=sys.argv[1:]; tool=pathlib.Path(sys.argv[0]).name
state=json.loads((base/'state.json').read_text())
with (base/'calls.jsonl').open('a') as log:log.write(json.dumps([tool]+args)+'\n')
def save(): (base/'state.json').write_text(json.dumps(state))
def emit(value): print(json.dumps(value))
if tool=='docker':
    if args[0]=='inspect':
        names=[a for a in args[1:] if not a.startswith('-')]
        emit([{'Id':state.get('container_id','node-id') if n=='k3d-openchoreo-server-0' else n+'-id','Name':'/'+n,'State':{'Running':state['running'] if n.startswith('k3d-') else True}} for n in names])
    elif args[0]=='cp':
        if state.get('copy_fail'): print('SECRET-IN-EXTERNAL-STDERR',file=sys.stderr);sys.exit(1)
        sys.stdout.buffer.write((base/('server.tar' if args[1].endswith('/server') else 'storage.tar')).read_bytes())
    else: sys.exit(9)
elif tool=='k3d':
    if args==['cluster','stop','openchoreo']:
        assert (base/'private/recovery-operation.json').exists(), 'stop before journal'
        state['running']=False;save()
        if state.pop('kill_on_stop',False): save();os.kill(os.getppid(),signal.SIGKILL)
    elif args==['cluster','start','openchoreo']: state['running']=True;save()
    else:sys.exit(9)
elif tool=='git':
    assert args[:2]==['bundle','create'];pathlib.Path(args[2]).write_bytes(b'fixture-source-bundle')
elif tool=='kubectl':
    assert args[:2]==['--context','fixture-context'];args=args[2:]
    if args[:2]==['config','view']:
        emit({'contexts':[{'name':'fixture-context','context':{'cluster':'fixture'}}],'clusters':[{'name':'fixture','cluster':{'server':'https://127.0.0.1:65530'}}]})
    elif args[0]=='wait':sys.exit(0)
    elif args[0]=='exec':
        if 'bao' in args:emit({'initialized':not state.get('uninitialized',False),'sealed':False})
        elif 'psql' in args:print('1' if state.get('training') else '0')
        else:sys.exit(9)
    elif args[:2]==['get','pods']:
        pods=[{'metadata':{'namespace':'ai-test','name':'database','labels':{'app.kubernetes.io/name':'vector-database'}},'status':{'phase':'Running'}}]
        if state.get('on_delete') and not state.get('pod_missing'):
            pod={'metadata':{'namespace':'openbao','name':'openbao-0','labels':{'app':'openbao','controller-revision-hash':'old' if state.get('pod_stale') else 'new'},
                             'ownerReferences':[{'apiVersion':'apps/v1','kind':'StatefulSet','name':'openbao','uid':'foreign' if state.get('pod_foreign_owner') else 'bao-uid','controller':True}]},
                 'status':{'phase':'Running','conditions':[{'type':'Ready','status':'False' if state.get('pod_unready') else 'True'}]}}
            if state.get('pod_terminating'):pod['metadata']['deletionTimestamp']='2026-11-16T08:00:00Z'
            if state.get('pod_wrong_ordinal'):pod['metadata']['name']='openbao-5'
            pods.append(pod)
            if state.get('pod_extra'):
                import copy
                extra=copy.deepcopy(pod);extra['metadata']['name']='openbao-1';pods.append(extra)
        if state.get('workflow'):pods.append({'metadata':{'namespace':'workflows-default','name':'active'},'status':{'phase':'Running'}})
        emit({'items':pods})
    elif args[:2]==['get','deployments,statefulsets']:
        emit({'items':[{'kind':'Deployment','metadata':{'namespace':'external-secrets','name':'external-secrets','generation':2},'spec':{'replicas':1},'status':{'observedGeneration':1 if state.get('stale_generation') else 2,'readyReplicas':1,'updatedReplicas':1,'availableReplicas':1}}, {'kind':'StatefulSet','metadata':{'namespace':'openbao','name':'openbao','generation':3,'uid':'bao-uid'},'spec':{'replicas':1,'updateStrategy':{'type':'OnDelete' if state.get('on_delete') else 'RollingUpdate'}},'status':{'observedGeneration':2 if state.get('stateful_stale_generation') else 3,'readyReplicas':1,'updatedReplicas':1,'currentRevision':'old' if state.get('on_delete') or state.get('rolling_stale_revision') else 'a','updateRevision':'new' if state.get('on_delete') else 'a'}}]})
    elif args[:2]==['get','services']:
        services=[{'metadata':{'namespace':'openbao','name':'openbao'},'spec':{'selector':{'app':'openbao'}}}]
        if state.get('standby_missing'):services.append({'metadata':{'namespace':'openbao','name':'openbao-standby'},'spec':{'selector':{'openbao-active':'false'}}})
        if state.get('discovery_missing'):services.append({'metadata':{'namespace':'openbao','name':'openbao-internal'},'spec':{'selector':{'app':'openbao'},'publishNotReadyAddresses':True}})
        emit({'items':services})
    elif args[:2]==['get','endpoints']:emit({'items':[{'metadata':{'namespace':'openbao','name':'openbao'},'subsets':[] if state.get('no_endpoints') else [{'addresses':[{'ip':'10.0.0.1'}]}]}]})
    elif args[:2]==['get','externalsecrets,clustersecretstores']:
        emit({'items':[{'metadata':{'namespace':'ai-test','name':'credentials','generation':1},'status':{'conditions':[{'type':'Ready','status':'False' if state.get('eso_failed') else 'True','observedGeneration':1}]}}]})
    elif args[:2]==['get','pv,pvc,statefulsets,deployments,configmaps']:emit({'items':[]})
    else:print('unexpected fixture command',args,file=sys.stderr);sys.exit(9)
else:sys.exit(9)
'''


@pytest.fixture
def operation(tmp_path):
    private=tmp_path/'private';(private/'edge').mkdir(parents=True);private.chmod(0o700)
    runtime=tmp_path/'runtime.json';runtime.write_text(json.dumps({'namespaces':{'ai-lab':'ai-test','ml-lab':'ml-test'}}))
    tools=tmp_path/'bin';tools.mkdir()
    for name in ('docker','k3d','kubectl','git'):
        path=tools/name;path.write_text(FAKE);path.chmod(0o700)
    for archive,names in [('server',['state.db']),('storage',['identity.db','catalog.db','identity2.db','catalog2.db'])]:
        with tarfile.open(tmp_path/(archive+'.tar'),'w') as target:
            for name in names:
                file=tmp_path/name
                with sqlite3.connect(file) as database:database.execute('create table fixture (id integer)')
                target.add(file,arcname=name)
    config={'private':str(private),'install':str(tmp_path),'runtime':str(runtime),'root':str(ROOT),'context':'fixture-context',
            'executables':{name:str(tools/name) for name in ('docker','k3d','kubectl','git')},
            'min_free_bytes':0,'ready_timeout':0.2,'poll_interval':0.01,'retention':3}
    (tmp_path/'config.json').write_text(json.dumps(config))
    (tmp_path/'state.json').write_text(json.dumps({'running':True}))
    return Operation(tmp_path)


class Operation:
    def __init__(self,path):self.path=path
    @property
    def private(self):return self.path/'private'
    def state(self,**changes):
        file=self.path/'state.json';data=json.loads(file.read_text());data.update(changes);file.write_text(json.dumps(data));return data
    def run(self,*args,module='deploy.recovery'):
        return subprocess.run([sys.executable,'-m',module,'--config',str(self.path/'config.json'),*args],cwd=ROOT,
                              env={**os.environ,'OPERATIONS_FIXTURE':str(self.path)},capture_output=True,text=True,timeout=20)
    def calls(self):
        file=self.path/'calls.jsonl';return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []


def test_resume_never_starts_a_manually_stopped_cluster(operation):
    operation.state(running=False)
    result=operation.run('resume')
    assert result.returncode==0,result.stdout+result.stderr
    assert json.loads(result.stdout)['resume']=='not_needed'
    assert not operation.state()['running']
    assert not any(call[0]=='k3d' for call in operation.calls())


def test_killed_cold_stop_can_resume_our_journal_only(operation):
    operation.state(kill_on_stop=True)
    result=operation.run('snapshot')
    assert result.returncode==-signal.SIGKILL,result.stdout+result.stderr
    journal=operation.private/'recovery-operation.json'
    assert journal.exists() and journal.stat().st_mode & 0o777==0o600
    assert not operation.state()['running']
    assert (operation.private/'edge/maintenance.flag').exists()
    result=operation.run('resume')
    assert result.returncode==0,result.stdout+result.stderr
    assert operation.state()['running'] and not journal.exists()
    assert not (operation.private/'edge/maintenance.flag').exists()


@pytest.mark.parametrize('change',[{'container_id':'replaced-node'},{'uninitialized':True},{'stale_generation':True},{'no_endpoints':True}])
def test_resume_preserves_unsafe_or_not_ready_maintenance(operation,change):
    operation.state(kill_on_stop=True);result=operation.run('snapshot')
    assert result.returncode==-signal.SIGKILL
    operation.state(**change)
    result=operation.run('resume')
    assert result.returncode!=0
    assert (operation.private/'recovery-operation.json').exists()
    assert (operation.private/'edge/maintenance.flag').exists()
    if 'container_id' in change:assert not operation.state()['running']


def test_resume_respects_operation_lock(operation):
    lock=(operation.private/'recovery.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    try:
        result=operation.run('resume')
        assert result.returncode!=0 and 'Another recovery operation' in result.stdout
        assert not any(call[0]=='k3d' for call in operation.calls())
    finally:lock.close()


@pytest.mark.parametrize('activity',['workflow','training'])
def test_snapshot_refuses_active_work_without_stopping(operation,activity):
    operation.state(**{activity:True})
    result=operation.run('snapshot')
    assert result.returncode!=0
    assert ('Native workflow active' if activity=='workflow' else 'Application training active') in result.stdout
    assert not (operation.private/'recovery-operation.json').exists()
    assert not any(call[0]=='k3d' for call in operation.calls())


def test_verified_snapshot_and_retention_preserve_unknown_and_modified_archives(operation):
    archives=[]
    for _ in range(4):
        result=operation.run('snapshot');assert result.returncode==0,result.stdout+result.stderr
        state=json.loads((operation.private/'last-recovery.json').read_text());archives.append(Path(state['archive']))
        assert state['sqlite_integrity_checks']==5 and state['off_machine']=='unconfigured/unverified'
    assert not archives[0].exists() and all(path.exists() for path in archives[1:])
    unknown=operation.path/'backups/internal-recovery-unknown.tar.gz.age';unknown.write_bytes(b'unknown-source')
    archives[1].write_bytes(b'changed-owned-file')
    result=operation.run('snapshot');assert result.returncode==0,result.stdout+result.stderr
    assert unknown.read_bytes()==b'unknown-source' and archives[1].read_bytes()==b'changed-owned-file'
    state_before=(operation.private/'last-recovery.json').read_bytes()
    operation.state(copy_fail=True)
    result=operation.run('snapshot');assert result.returncode!=0
    assert (operation.private/'last-recovery.json').read_bytes()==state_before
    assert 'SECRET-IN-EXTERNAL-STDERR' not in result.stdout+result.stderr
    assert operation.state()['running'] and not (operation.private/'edge/maintenance.flag').exists()


@pytest.fixture
def https_edge(operation):
    """A real trusted HTTPS socket; curl must reject an unrelated CA."""
    import http.server
    import ssl
    import threading
    cert=operation.private/'edge/server.crt';key=operation.private/'edge/server.key'
    subprocess.run(['openssl','req','-new','-newkey','rsa:2048','-nodes','-x509','-days','30',
                    '-keyout',str(key),'-out',str(cert),'-subj','/CN=127.0.0.1',
                    '-addext','subjectAltName=IP:127.0.0.1'],check=True,capture_output=True)
    (operation.private/'edge/ca.crt').write_bytes(cert.read_bytes())
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            allowed=operation.state().get('public_api',False)
            self.send_response(200 if self.path=='/__healthz' or allowed else 401)
            self.send_header('Content-Length','2');self.end_headers();self.wfile.write(b'ok')
        def log_message(self,*args):pass
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(cert,key)
    server.socket=context.wrap_socket(server.socket,server_side=True)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    url='https://127.0.0.1:'+str(server.server_port)
    config_path=operation.path/'config.json';config=json.loads(config_path.read_text())
    config['health']={'https_urls':[url+'/__healthz'],'denied_urls':[url+'/api/documents'],
                      'certificate_warning_days':7,'min_disk_bytes':0,'min_memory_bytes':0}
    config_path.write_text(json.dumps(config))
    result=operation.run('snapshot');assert result.returncode==0,result.stdout+result.stderr
    yield operation
    server.shutdown();server.server_close();thread.join(timeout=5)


def test_health_separates_workload_health_from_unconfigured_remote_resilience(https_edge):
    operation=https_edge
    result=operation.run('check',module='deploy.healthcheck')
    assert result.returncode==0,result.stdout+result.stderr
    status=json.loads(result.stdout)
    assert status['local']=='healthy' and status['resilience']=='degraded'
    assert status['off_machine']=='unconfigured/unverified'
    assert status['checks']['https']=='ok' and status['checks']['unauthenticated_api']=='ok'
    saved=operation.private/'health-status.json';assert saved.stat().st_mode & 0o777==0o600
    alert=json.loads((operation.private/'health-alert.json').read_text())
    assert alert['delivery']=='local only' and 'off_machine' in alert['resilience_failures']
    # Health also owns safe journal recovery, while missing journals never start clusters.
    operation.state(kill_on_stop=True);assert operation.run('snapshot').returncode==-signal.SIGKILL
    result=operation.run('check',module='deploy.healthcheck')
    assert result.returncode==0,result.stdout+result.stderr
    assert operation.state()['running'] and not (operation.private/'recovery-operation.json').exists()


@pytest.mark.parametrize('failure',['wrong_ca','public_api','eso_failed','expired_soon','host_disk','host_memory'])
def test_health_detects_real_tls_authentication_and_ready_state_failures(https_edge,failure):
    operation=https_edge
    if failure=='wrong_ca':
        subprocess.run(['openssl','req','-new','-newkey','rsa:2048','-nodes','-x509','-days','30',
                        '-keyout',str(operation.path/'wrong.key'),'-out',str(operation.private/'edge/ca.crt'),
                        '-subj','/CN=unrelated-ca'],check=True,capture_output=True)
    elif failure in ('expired_soon','host_disk','host_memory'):
        path=operation.path/'config.json';config=json.loads(path.read_text())
        key={'expired_soon':'certificate_warning_days','host_disk':'min_disk_bytes','host_memory':'min_memory_bytes'}[failure]
        config['health'][key]=31 if failure=='expired_soon' else 10**30;path.write_text(json.dumps(config))
    else:operation.state(**{failure:True})
    result=operation.run('check',module='deploy.healthcheck')
    assert result.returncode==1,result.stdout+result.stderr
    status=json.loads(result.stdout);assert status['local']=='failed'
    check={'wrong_ca':'https','public_api':'unauthenticated_api','eso_failed':'workloads','expired_soon':'certificate_expiry','host_disk':'host_disk','host_memory':'host_memory'}[failure]
    assert status['checks'][check]=='failed'


def test_health_stale_backup_degrades_resilience_without_failing_workloads(https_edge):
    operation=https_edge
    path=operation.private/'last-recovery.json';state=json.loads(path.read_text())
    state['verified_at']='2000-01-01T00:00:00+00:00';path.write_text(json.dumps(state))
    result=operation.run('check',module='deploy.healthcheck')
    assert result.returncode==0,result.stdout+result.stderr
    status=json.loads(result.stdout)
    assert status['local']=='healthy' and status['checks']['backup']=='failed'


def test_install_systemd_generates_stable_private_bounded_user_units(operation):
    output=operation.path/'user-units'
    result=operation.run('install-systemd','--output-dir',str(output),module='deploy.healthcheck')
    assert result.returncode==0,result.stdout+result.stderr
    units={path.name:path.read_text() for path in output.iterdir()}
    assert set(units)=={'ai-forge-backup.service','ai-forge-backup.timer','ai-forge-health.service','ai-forge-health.timer',
                       'ai-forge-tls-renew.service','ai-forge-tls-renew.timer'}
    import configparser, shlex
    for name,raw in units.items():
        parser=configparser.ConfigParser(interpolation=None);parser.read_string(raw)
        if name.endswith('.service'):
            assert parser['Service']['WorkingDirectory']==str(ROOT)
            command=shlex.split(parser['Service']['ExecStart'])
            assert command[0]==sys.executable
            assert command[1:3]==['-m','deploy.recovery' if name=='ai-forge-backup.service' else 'deploy.healthcheck']
            assert parser['Service']['UMask']=='0077'
            assert 0 < int(parser['Service']['TimeoutStartSec']) <= 3600
            assert parser['Service']['StandardOutput'].startswith('append:')
            assert str(operation.private) in parser['Service']['StandardOutput']
    result=subprocess.run(['systemd-analyze','--user','verify',*map(str,output.iterdir())],capture_output=True,text=True)
    assert result.returncode==0 and not result.stderr,result.stdout+result.stderr
    assert not any(call[0]=='k3d' for call in operation.calls())


def test_resume_refuses_foreign_ownership_and_context(operation):
    operation.state(kill_on_stop=True);assert operation.run('snapshot').returncode==-signal.SIGKILL
    journal=operation.private/'recovery-operation.json';original=journal.read_bytes()
    journal.chmod(0o644)
    result=operation.run('resume');assert result.returncode!=0 and not operation.state()['running']
    journal.chmod(0o600)
    flag=operation.private/'edge/maintenance.flag';flag.write_text('{"operation":"foreign-operation"}')
    result=operation.run('resume');assert result.returncode!=0 and not operation.state()['running']
    assert journal.read_bytes()==original


def test_failed_sqlite_validation_preserves_last_verified_state(operation):
    result=operation.run('snapshot');assert result.returncode==0,result.stdout+result.stderr
    before=(operation.private/'last-recovery.json').read_bytes()
    with tarfile.open(operation.path/'server.tar','w') as archive:
        raw=b'SQLite format 3\x00'+b'invalid-database-page'*100
        item=tarfile.TarInfo('state.db');item.size=len(raw);archive.addfile(item,io.BytesIO(raw))
    result=operation.run('snapshot');assert result.returncode!=0
    assert (operation.private/'last-recovery.json').read_bytes()==before
    assert not (operation.private/'recovery-operation.json').exists()
    assert operation.state()['running']


def test_health_reports_active_maintenance_without_touching_cluster(operation):
    lock=(operation.private/'recovery.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    try:
        result=operation.run('check',module='deploy.healthcheck')
        assert result.returncode==0,result.stdout+result.stderr
        assert json.loads(result.stdout)['local']=='maintenance'
        assert not operation.calls()
    finally:lock.close()


def test_renewal_uses_canonical_edge_entrypoint_and_defers_during_maintenance(operation):
    root=operation.path/'checkout';(root/'deploy').mkdir(parents=True)
    (root/'deploy/__init__.py').write_text('')
    (root/'deploy/internal.py').write_text("import os,pathlib,sys\nassert sys.argv[1:]==['start-edge']\npathlib.Path(os.environ['OPERATIONS_FIXTURE'],'renewed').touch()\n")
    config_path=operation.path/'config.json';config=json.loads(config_path.read_text());config['root']=str(root)
    config_path.write_text(json.dumps(config))
    flag=operation.private/'edge/maintenance.flag';flag.write_text('operator-owned maintenance')
    result=operation.run('renew-edge',module='deploy.healthcheck')
    assert result.returncode!=0 and not (operation.path/'renewed').exists()
    flag.unlink()
    result=operation.run('renew-edge',module='deploy.healthcheck')
    assert result.returncode==0,result.stdout+result.stderr
    assert (operation.path/'renewed').exists()


def test_invalid_retention_inventory_cannot_replace_last_verified_state(operation):
    result=operation.run('snapshot');assert result.returncode==0,result.stdout+result.stderr
    before=(operation.private/'last-recovery.json').read_bytes()
    path=operation.private/'recovery-inventory.json';inventory=json.loads(path.read_text())
    inventory['backups'].append({'archive':None})
    path.write_text(json.dumps(inventory))
    result=operation.run('snapshot');assert result.returncode!=0
    assert (operation.private/'last-recovery.json').read_bytes()==before


def test_snapshot_cannot_follow_private_symlink_to_the_excluded_decryption_key(operation):
    (operation.private/'identity-alias').symlink_to(operation.private/'recovery.agekey')
    result=operation.run('snapshot')
    assert result.returncode!=0
    assert not (operation.private/'last-recovery.json').exists()
    assert operation.state()['running']


def test_snapshot_never_takes_ownership_of_an_already_stopped_cluster(operation):
    operation.state(running=False)
    result=operation.run('snapshot')
    assert result.returncode!=0 and 'manually stopped' in result.stdout
    assert not (operation.private/'recovery-operation.json').exists()
    assert not any(call[0]=='k3d' for call in operation.calls())


def test_resume_rejects_changed_checkout_context_binding(operation):
    operation.state(kill_on_stop=True);assert operation.run('snapshot').returncode==-signal.SIGKILL
    path=operation.path/'config.json';config=json.loads(path.read_text());config['root']=str(operation.path/'different-checkout')
    path.write_text(json.dumps(config))
    result=operation.run('resume')
    assert result.returncode!=0 and not operation.state()['running']
    assert (operation.private/'recovery-operation.json').exists()



def test_explicit_optional_service_roles_and_discovery_do_not_hide_core_service_failures(https_edge):
    operation=https_edge
    operation.state(standby_missing=True,discovery_missing=True)
    path=operation.path/'config.json';config=json.loads(path.read_text())
    config['health']['optional_services']=['openbao/openbao-standby']
    path.write_text(json.dumps(config))
    result=operation.run('check',module='deploy.healthcheck')
    assert result.returncode==0,result.stdout+result.stderr
    status=json.loads(result.stdout)
    assert status['workload_details']['optional_services_without_endpoints']==1
    assert status['workload_details']['discovery_services']==1
    operation.state(no_endpoints=True)
    result=operation.run('check',module='deploy.healthcheck')
    assert result.returncode==1 and json.loads(result.stdout)['checks']['workloads']=='failed'



def test_orphan_stop_holds_exclusion_until_completion_before_resume(operation):
    import time
    executable=operation.path/'bin/k3d'
    source=executable.read_text().replace("state['running']=False;save()", """if state.get('kill_before_stop'):
            os.kill(os.getppid(),signal.SIGKILL)
            import time
            while not (base/'allow-stop').exists():time.sleep(0.01)
        state['running']=False;save()
        (base/'stop-completed').touch()""")
    executable.write_text(source)
    operation.state(kill_before_stop=True)
    with (operation.path/'snapshot.log').open('w') as log:
        snapshot=subprocess.Popen([sys.executable,'-m','deploy.recovery','--config',str(operation.path/'config.json'),'snapshot'],cwd=ROOT,
                                  env={**os.environ,'OPERATIONS_FIXTURE':str(operation.path)},stdout=log,stderr=log)
        try:
            assert snapshot.wait(timeout=20)==-signal.SIGKILL
            pending=operation.run('resume')
            assert pending.returncode!=0 and 'Another recovery operation is active' in pending.stdout
            assert (operation.private/'recovery-operation.json').exists()
            assert (operation.private/'edge/maintenance.flag').exists()
            assert not any(call[:3]==['k3d','cluster','start'] for call in operation.calls())
            (operation.path/'allow-stop').touch()
            deadline=time.monotonic()+5
            while not (operation.path/'stop-completed').exists() and time.monotonic()<deadline:time.sleep(0.01)
            assert (operation.path/'stop-completed').exists()
            # Completion is observed before the process necessarily exits/releases its fd.
            deadline=time.monotonic()+5
            while True:
                resumed=operation.run('resume')
                if resumed.returncode==0:break
                assert 'Another recovery operation is active' in resumed.stdout
                assert time.monotonic()<deadline
                time.sleep(0.01)
            assert operation.state()['running']
            assert not (operation.private/'recovery-operation.json').exists()
            assert not (operation.private/'edge/maintenance.flag').exists()
        finally:
            (operation.path/'allow-stop').touch()
            if snapshot.poll() is None:snapshot.kill();snapshot.wait()


def test_ondelete_resume_accepts_current_owned_ready_pods_with_old_current_revision(operation):
    operation.state(kill_on_stop=True);assert operation.run('snapshot').returncode==-signal.SIGKILL
    operation.state(on_delete=True)
    result=operation.run('resume')
    assert result.returncode==0,result.stdout+result.stderr
    assert not (operation.private/'recovery-operation.json').exists()
    assert not (operation.private/'edge/maintenance.flag').exists()


@pytest.mark.parametrize('failure',['pod_stale','pod_missing','pod_unready','pod_foreign_owner','pod_terminating','pod_extra','pod_wrong_ordinal','stateful_stale_generation'])
def test_ondelete_resume_rejects_stale_missing_unowned_or_unready_pods(operation,failure):
    operation.state(kill_on_stop=True);assert operation.run('snapshot').returncode==-signal.SIGKILL
    operation.state(on_delete=True,**{failure:True})
    result=operation.run('resume')
    assert result.returncode!=0
    assert (operation.private/'recovery-operation.json').exists()
    assert (operation.private/'edge/maintenance.flag').exists()


def test_health_accepts_current_owned_ondelete_pods(https_edge):
    https_edge.state(on_delete=True)
    result=https_edge.run('check',module='deploy.healthcheck')
    assert result.returncode==0,result.stdout+result.stderr
    assert json.loads(result.stdout)['checks']['workloads']=='ok'


def test_timed_out_stop_preserves_ownership_until_late_daemon_stop_is_observed(operation):
    import time
    executable=operation.path/'bin/k3d'
    daemon=operation.path/'daemon.py'
    daemon.write_text("import json,pathlib,sys,time\nbase=pathlib.Path(sys.argv[1])\nwhile not (base/'allow-daemon-stop').exists():time.sleep(0.01)\nstate=json.loads((base/'state.json').read_text());state['running']=False;(base/'state.json').write_text(json.dumps(state));(base/'daemon-stop-completed').touch()\n")
    source=executable.read_text().replace("state['running']=False;save()", """if state.get('daemon_stop'):
            import subprocess,time
            subprocess.Popen([sys.executable,str(base/'daemon.py'),str(base)],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True,start_new_session=True)
            while not (base/'daemon-stop-completed').exists():time.sleep(0.01)
        state['running']=False;save()""")
    executable.write_text(source)
    config_path=operation.path/'config.json';config=json.loads(config_path.read_text());config['stop_timeout']=0.2
    config_path.write_text(json.dumps(config));operation.state(daemon_stop=True)
    try:
        result=operation.run('snapshot')
        assert result.returncode!=0,result.stdout+result.stderr
        assert operation.state()['running']
        assert (operation.private/'recovery-operation.json').exists()
        assert (operation.private/'edge/maintenance.flag').exists()
        assert not any(call[:3]==['k3d','cluster','start'] for call in operation.calls())
        result=operation.run('resume')
        assert result.returncode!=0
        assert not any(call[:3]==['k3d','cluster','start'] for call in operation.calls())
        (operation.path/'allow-daemon-stop').touch()
        deadline=time.monotonic()+5
        while not (operation.path/'daemon-stop-completed').exists() and time.monotonic()<deadline:time.sleep(0.01)
        assert (operation.path/'daemon-stop-completed').exists()
        result=operation.run('resume')
        assert result.returncode==0,result.stdout+result.stderr
        assert operation.state()['running'] and not (operation.private/'recovery-operation.json').exists()
    finally:(operation.path/'allow-daemon-stop').touch()


def test_orphan_start_keeps_ownership_until_the_child_finishes(operation):
    import time
    operation.state(kill_on_stop=True);assert operation.run('snapshot').returncode==-signal.SIGKILL
    executable=operation.path/'bin/k3d'
    source=executable.read_text().replace("elif args==['cluster','start','openchoreo']: state['running']=True;save()", """elif args==['cluster','start','openchoreo']:
        if state.pop('kill_before_start',False):
            save();os.kill(os.getppid(),signal.SIGKILL)
            import time
            while not (base/'allow-start').exists():time.sleep(0.01)
        state['running']=True;save();(base/'start-completed').touch()""")
    executable.write_text(source);operation.state(kill_before_start=True)
    with (operation.path/'resume.log').open('w') as log:
        resume=subprocess.Popen([sys.executable,'-m','deploy.recovery','--config',str(operation.path/'config.json'),'resume'],cwd=ROOT,
                                env={**os.environ,'OPERATIONS_FIXTURE':str(operation.path)},stdout=log,stderr=log)
        try:
            assert resume.wait(timeout=20)==-signal.SIGKILL
            result=operation.run('resume')
            assert result.returncode!=0 and 'Another recovery operation is active' in result.stdout
            assert (operation.private/'recovery-operation.json').exists()
            assert (operation.private/'edge/maintenance.flag').exists()
            (operation.path/'allow-start').touch()
            deadline=time.monotonic()+5
            while not (operation.path/'start-completed').exists() and time.monotonic()<deadline:time.sleep(0.01)
            assert (operation.path/'start-completed').exists()
            deadline=time.monotonic()+5
            while True:
                result=operation.run('resume')
                if result.returncode==0:break
                assert 'Another recovery operation is active' in result.stdout
                assert time.monotonic()<deadline
                time.sleep(0.01)
            assert operation.state()['running'] and not (operation.private/'recovery-operation.json').exists()
        finally:
            (operation.path/'allow-start').touch()
            if resume.poll() is None:resume.kill();resume.wait()



def test_rolling_update_still_rejects_stale_controller_revision(operation):
    operation.state(kill_on_stop=True);assert operation.run('snapshot').returncode==-signal.SIGKILL
    operation.state(rolling_stale_revision=True)
    result=operation.run('resume')
    assert result.returncode!=0
    assert (operation.private/'recovery-operation.json').exists()
    assert (operation.private/'edge/maintenance.flag').exists()
