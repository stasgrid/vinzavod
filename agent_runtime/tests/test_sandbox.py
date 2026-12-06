import json
import sys
import pytest
from .test_adapter import bundle


def test_remote_executor_receives_bundle_and_failure_is_not_accepted(monkeypatch, tmp_path):
    from agent_runtime.sandbox import validate_in_sandbox
    remote = tmp_path / 'remote.py'
    remote.write_text('import sys,json\nr=json.load(sys.stdin)\nassert r["port"] == 8080\nassert r["health_path"] == "/health"\nassert r["files"][0]["path"] == "app.py"\nprint(json.dumps({"ok":False}))\n')
    monkeypatch.setenv('FACTORY_SANDBOX_COMMAND', json.dumps([sys.executable, str(remote)]))
    with pytest.raises(RuntimeError): validate_in_sandbox(bundle())


def test_remote_executor_success_contract(monkeypatch, tmp_path):
    from agent_runtime.sandbox import validate_in_sandbox
    remote = tmp_path / 'remote.py'
    remote.write_text('import sys,json\nr=json.load(sys.stdin)\nassert len(r["files"]) == 2\nprint(json.dumps({"ok":True,"health_status":200,"runtime":"agent-substrate-gvisor","actor":"check-example"}))\n')
    monkeypatch.setenv('FACTORY_SANDBOX_COMMAND', json.dumps([sys.executable, str(remote)]))
    evidence = validate_in_sandbox(bundle())
    assert evidence == {'ok':True,'health_status':200,'runtime':'agent-substrate-gvisor','actor':'check-example'}


def test_remote_executor_requires_health_evidence(monkeypatch, tmp_path):
    from agent_runtime.sandbox import validate_in_sandbox
    monkeypatch.setenv('FACTORY_SANDBOX_COMMAND', json.dumps([sys.executable, '-c', 'print(\'{"ok":true}\')']))
    with pytest.raises(RuntimeError): validate_in_sandbox(bundle())


@pytest.mark.skipif(__import__('os').environ.get('FACTORY_RUN_DOCKER_TESTS') != '1', reason='explicit Docker integration opt-in')
def test_real_docker_health_and_readonly_root(monkeypatch):
    from agent_runtime.sandbox import validate_in_sandbox
    monkeypatch.delenv('FACTORY_SANDBOX_COMMAND', raising=False)
    validate_in_sandbox(bundle())
    files = bundle()
    # Mutation caught: removing --read-only permits this application to start.
    files[0]['content'] = 'open("/must-not-be-writable", "w").write("bad")\n' + files[0]['content']
    with pytest.raises(RuntimeError): validate_in_sandbox(files)


def test_nonzero_bridge_preserves_private_diagnostics_and_classifies_app_exit(monkeypatch, tmp_path):
    from agent_runtime.sandbox import validate_in_sandbox, SandboxError
    bridge = tmp_path / 'bridge.py'
    bridge.write_text('import json,sys\nprint(json.dumps({"ok":False,"error":{"kind":"app_exit","stderr":"private candidate traceback","returncode":1}}))\nprint("secret diagnostic",file=sys.stderr)\nsys.exit(1)\n')
    monkeypatch.setenv('FACTORY_SANDBOX_COMMAND',json.dumps([sys.executable,str(bridge)]))
    with pytest.raises(SandboxError) as caught:
        validate_in_sandbox(bundle())
    assert caught.value.category == 'app'
    assert caught.value.code == 'app_exit'
    assert 'private candidate traceback' in json.dumps(caught.value.diagnostics)
    assert 'secret diagnostic' in json.dumps(caught.value.diagnostics)
    assert 'private candidate traceback' not in str(caught.value)
    assert 'secret diagnostic' not in str(caught.value)


def test_actor_resume_failure_is_infrastructure_not_repairable(monkeypatch, tmp_path):
    from agent_runtime.sandbox import validate_in_sandbox, SandboxError
    monkeypatch.setenv('FACTORY_SANDBOX_COMMAND',json.dumps([sys.executable,'-c', 'import sys; print("error resuming actor factory/check-test",file=sys.stderr);sys.exit(1)']))
    with pytest.raises(SandboxError) as caught:
        validate_in_sandbox(bundle())
    assert caught.value.category == 'infrastructure'


def test_remote_stderr_does_not_become_public_error(monkeypatch):
    from agent_runtime.sandbox import validate_in_sandbox, SandboxError
    monkeypatch.setenv('FACTORY_SANDBOX_COMMAND',json.dumps([sys.executable,'-c', 'import sys;print("API_KEY=private-value",file=sys.stderr);sys.exit(2)']))
    with pytest.raises(SandboxError) as caught:
        validate_in_sandbox(bundle())
    assert caught.value.category == 'unknown'
    assert 'private-value' not in str(caught.value)


@pytest.mark.parametrize('detail,code,category',[
    ({'category':'application','code':'app_exited','stage':'execute'},'app_exit','app'),
    ({'category':'application','code':'health_timeout','stage':'execute'},'health_timeout','app'),
    ({'category':'runtime','code':'actor_resume_failed','stage':'execute'},'actor_unavailable','infrastructure'),
    ({'category':'runtime','code':'create_timeout','stage':'create'},'command_timeout','infrastructure'),
    ({'category':'validation','code':'invalid_payload','stage':'input'},'invalid_payload','configuration'),
])
def test_actual_substrate_stderr_error_protocol(monkeypatch,detail,code,category):
    from agent_runtime.sandbox import validate_in_sandbox,SandboxError
    script='import json,sys;print(json.dumps('+repr({'ok':False,'error':detail})+'),file=sys.stderr);sys.exit(1)'
    monkeypatch.setenv('FACTORY_SANDBOX_COMMAND',json.dumps([sys.executable,'-c',script]))
    with pytest.raises(SandboxError) as caught:validate_in_sandbox(bundle())
    assert caught.value.code==code
    assert caught.value.category==category
