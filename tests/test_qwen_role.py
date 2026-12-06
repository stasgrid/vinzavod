import json
from uuid import uuid4

import httpx
import pytest

from agent_runtime import qwen_role


def test_native_qwen_uses_a_bounded_text_role_for_the_verified_local_profile(tmp_path, monkeypatch):
    profile_id = str(uuid4())
    conversation = {}
    seen = []

    def request(req):
        path = req.url.path
        if path == '/api/agent-profiles/Qwen-4':
            data = {'profile': {'id':profile_id, 'llm_profile_ref':'Qwen-4'}}
        elif path == '/api/profiles/Qwen-4':
            data = {'config': {'model':'openai/qwen4-35b-a3b', 'base_url':qwen_role.BASE_URL,
                               'max_input_tokens':122880, 'max_output_tokens':8192}}
        elif path == '/api/conversations':
            body = json.loads(req.content)
            assert body['confirmation_policy'] == {'kind':'AlwaysConfirm'}
            agent = body['agent']
            assert agent['tools'] == agent['include_default_tools'] == []
            assert 'Review' in agent['system_prompt']
            llm = agent['llm']
            assert llm['model'] == 'openai/qwen4-35b-a3b' and llm['base_url'] == qwen_role.BASE_URL
            assert llm['max_input_tokens'] + llm['max_output_tokens'] == 131072
            assert llm['timeout'] < qwen_role.TIMEOUT and llm['num_retries'] == 1
            kwargs = llm['litellm_extra_body']['chat_template_kwargs']
            assert kwargs == {'reasoning_effort':'off', 'enable_thinking':False}
            assert llm['litellm_extra_body']['response_format']['json_schema']['schema'] == {'type':'object'}
            assert body['workspace']['working_dir'].startswith(str(tmp_path))
            assert 'Input JSON:' in body['initial_message']['content'][0]['text']
            conversation['id'] = body['conversation_id']
            data = conversation
        elif path.endswith('/events/search'):
            data = {'items':[{'kind':'MessageEvent', 'source':'user', 'llm_message':{'content':[]}},
                             {'kind':'ActionEvent', 'source':'agent', 'action':{'kind':'FinishAction', 'message':'{"ok":true}'}}]}
        elif path == '/api/conversations/' + conversation['id']:
            data = {'execution_status':'finished'}
        else:
            pytest.fail('Unexpected request ' + path)
        return httpx.Response(200, json=data)

    monkeypatch.setattr(qwen_role.Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(qwen_role, '_client', lambda: httpx.Client(base_url=qwen_role.CANVAS, transport=httpx.MockTransport(request)))
    assert qwen_role.generate('Review', {}, {'type':'object'}, on_conversation=seen.append) == '{"ok":true}'
    assert seen == [{'conversation_id': conversation['id'],
                     'conversation_url': qwen_role.CANVAS + '/conversations/' + conversation['id']}]


def test_gate_rejects_profile_redirected_to_a_different_model():
    def request(req):
        if '/agent-profiles/' in req.url.path:
            return httpx.Response(200, json={'profile':{'id':str(uuid4()), 'llm_profile_ref':'Qwen-4'}})
        return httpx.Response(200, json={'config':{'model':'openai/other-model', 'base_url':qwen_role.BASE_URL}})
    with httpx.Client(base_url=qwen_role.CANVAS, transport=httpx.MockTransport(request)) as client:
        with pytest.raises(ValueError, match='Проверьте модель'):
            qwen_role._model_config(client)


def test_harness_switches_new_generation_and_preserves_a_completed_codex_review(tmp_path):
    from factory.app import create_app
    from fastapi.testclient import TestClient

    app = create_app(tmp_path, start_workers=False)
    payload = {'title':'Задача', 'prompt':'Справочник смен', 'slug':'shift-check', 'start':False, 'model_provider':'codex'}
    with TestClient(app, base_url='http://127.0.0.1') as api:
        for mode in ('single', 'swarm'):
            draft = api.post('/api/tasks', json=payload).json()
            launch = api.post('/api/tasks/' + draft['id'] + '/harness', json={'execution_mode':mode})
            assert launch.status_code == 202
            record = launch.json()
            assert record['model_provider'] == 'qwen4' and record['execution_mode'] == mode
            assert record['agent']['model'] == 'openai/qwen4-35b-a3b'
            assert record['harness']['agent_backend'] == 'OpenHands / Qwen4'
        historical = api.post('/api/tasks', json=payload).json()
        app.state.store.update(historical['id'], status='review')
        release = api.post('/api/tasks/' + historical['id'] + '/harness', json={})
        assert release.status_code == 202 and release.json()['model_provider'] == 'codex'
        assert 'agent_backend' not in release.json()['harness']


def test_repair_keeps_preceding_native_conversation_links():
    from factory.pipeline import conversation_record
    first = str(uuid4())
    second = str(uuid4())
    retried = conversation_record({'conversation_id': first}, {'conversation_id': second})
    assert retried == {'conversation_id':second,'conversation_ids':[first,second]}
    assert conversation_record(retried, {'conversation_id': second}) == retried


@pytest.mark.parametrize(('text','expected'), [
    ('{"contract":{"requirements":["entry"]}', '{"contract":{"requirements":["entry"]}}'),
    ('{"files":{"app.py":"incomplete', '{"files":{"app.py":"incomplete'),
    ('{"contract":{"requirements":[', '{"contract":{"requirements":['),
    ('{"ok":true} trailing', '{"ok":true} trailing'),
])
def test_native_answer_repairs_only_a_missing_outer_delimiter(text, expected):
    event = {'kind':'MessageEvent', 'source':'agent', 'llm_message':{'content':[{'type':'text','text':text}]}}
    assert qwen_role._answer([event]) == expected
