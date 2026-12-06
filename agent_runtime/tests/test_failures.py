"""Failure observability and bounded repair; model boundary replaced, real validator used."""
import json
import os
from pathlib import Path
import stat
import sys
import pytest
from .test_adapter import bundle


def setup(monkeypatch, tmp_path, kind, recover=False):
    from agent_runtime import adapter
    monkeypatch.setenv('FACTORY_LLM_BACKEND','ollama')
    monkeypatch.setenv('FACTORY_LLM_BASE_URL','http://127.0.0.1:11436/v1')
    monkeypatch.setenv('FACTORY_LLM_MODEL','qwen3:4b-instruct')
    monkeypatch.setenv('FACTORY_AGENT_MAX_REPAIRS','1')
    calls = []
    def generate_files(prompt, config, timeout):
        calls.append(prompt)
        files = bundle()
        if len(calls) > 1: files[0]['content'] += '\n# repaired by model\n'
        return files
    monkeypatch.setattr(adapter, '_generate_files', generate_files)
    bridge = tmp_path/'bridge.py'
    count = tmp_path/'count'
    bridge.write_text('import json,sys\nfrom pathlib import Path\nr=json.load(sys.stdin)\np=Path('+repr(str(count))+')\nn=int(p.read_text()) if p.exists() else 0\np.write_text(str(n+1))\n'+
        ('if n: print(json.dumps({"ok":True,"health_status":200,"runtime":"agent-substrate-gvisor","actor":"check-repaired"}));sys.exit(0)\n' if recover else '')+
        'print(json.dumps({"ok":False,"error":{"kind":'+repr(kind)+',"stderr":"private StartupFailure traceback"}}))\nsys.exit(1)\n')
    monkeypatch.setenv('FACTORY_SANDBOX_COMMAND',json.dumps([sys.executable,str(bridge)]))
    return adapter, calls


def test_failure_preserves_candidate_outside_build_context(monkeypatch, tmp_path):
    adapter, calls = setup(monkeypatch,tmp_path,'infrastructure')
    logs=[]
    workspace=tmp_path/'work'
    with pytest.raises(RuntimeError): adapter.generate('Build a service',workspace,logs.append)
    candidate=tmp_path/'failed-candidate.json'
    assert candidate.exists()
    assert stat.S_IMODE(candidate.stat().st_mode) == 0o600
    d=json.loads(candidate.read_text())
    assert d['status'] == 'failed'
    assert d['files'] == bundle()
    assert 'private StartupFailure traceback' in json.dumps(d['attempts'])
    assert 'private StartupFailure' not in '\n'.join(logs)
    assert not workspace.exists()
    assert len(calls) == 1


def test_explicit_app_exit_gets_one_model_repair_and_real_validation(monkeypatch,tmp_path):
    adapter,calls = setup(monkeypatch,tmp_path,'app_exit',recover=True)
    result=adapter.generate('Build a service',tmp_path/'work',lambda line:None)
    assert result['validation']['actor'] == 'check-repaired'
    assert result['repair_attempts'] == 1
    assert (tmp_path/'work/app.py').read_text().endswith('# repaired by model\n')
    assert 'app_exit' in calls[1]
    assert 'private StartupFailure traceback' in calls[1]
    assert json.loads((tmp_path/'failed-candidate.json').read_text())['status'] == 'repaired'


def test_repeated_app_failure_stops_after_one_repair(monkeypatch,tmp_path):
    adapter,calls = setup(monkeypatch,tmp_path,'app_exit')
    with pytest.raises(RuntimeError): adapter.generate('Build a service',tmp_path/'work',lambda line:None)
    assert len(calls) == 2
    assert len(json.loads((tmp_path/'failed-candidate.json').read_text())['attempts']) == 2
    assert not (tmp_path/'work').exists()


def test_failed_artifact_replaces_symlink_without_touching_target(monkeypatch,tmp_path):
    adapter,_ = setup(monkeypatch,tmp_path,'infrastructure')
    target=tmp_path/'untouched';target.write_text('keep')
    (tmp_path/'failed-candidate.json').symlink_to(target)
    with pytest.raises(RuntimeError): adapter.generate('Build a service',tmp_path/'work',lambda line:None)
    assert target.read_text() == 'keep'
    assert not (tmp_path/'failed-candidate.json').is_symlink()


def test_transient_actor_failure_retries_same_candidate_without_model_repair(monkeypatch,tmp_path):
    adapter,calls=setup(monkeypatch,tmp_path,'actor_unavailable',recover=True)
    result=adapter.generate('Build a service',tmp_path/'work',lambda line:None)
    assert len(calls)==1
    assert result['repair_attempts']==0
    assert result['infrastructure_retries']==1
    assert (tmp_path/'work/app.py').read_text()==bundle()[0]['content']


def test_actor_failure_retries_are_bounded(monkeypatch,tmp_path):
    adapter,calls=setup(monkeypatch,tmp_path,'actor_unavailable')
    monkeypatch.setenv('FACTORY_SANDBOX_MAX_RETRIES','2')
    with pytest.raises(RuntimeError):adapter.generate('Build a service',tmp_path/'work',lambda line:None)
    assert (tmp_path/'count').read_text()=='3'
    assert len(calls)==1
    artifact=json.loads((tmp_path/'failed-candidate.json').read_text())
    assert len(artifact['attempts'])==3
    assert artifact['validation']['category']=='infrastructure'


def test_repair_prompt_prioritizes_actual_error_over_large_response_body():
    from agent_runtime.adapter import _repair_prompt
    from agent_runtime.sandbox import SandboxError
    error=SandboxError('app_exit','app',{'stdout':'untrusted response'*2000,
        'error':'AttributeError: Handler has no attribute end; use end_headers'})
    request=_repair_prompt('Keep the requested app',bundle(),error)
    assert 'AttributeError: Handler has no attribute end' in request
    assert 'Keep the requested app' in request
