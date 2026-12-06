"""Run one text-only role using the stored Qwen-4 Agent Canvas profile."""
import json
from pathlib import Path
import re
from time import monotonic, sleep
from uuid import UUID, uuid4

import httpx

from agent_runtime.codex_role import CANVAS, _session_key, interrupt

MODEL = 'qwen4-35b-a3b'
BASE_URL = 'http://127.0.0.1:18084/v1'
PROFILE = 'Qwen-4'
TIMEOUT = 900


def _client(timeout=30):
    return httpx.Client(base_url=CANVAS, headers={'X-Session-API-Key': _session_key()},
                        trust_env=False, follow_redirects=False, timeout=timeout)


def _json(client, method, path, **kwargs):
    response = client.request(method, path, **kwargs)
    response.raise_for_status()
    return response.json()


def _model_config(client):
    profile = _json(client, 'GET', '/api/agent-profiles/' + PROFILE)['profile']
    if profile.get('llm_profile_ref') != PROFILE:
        raise ValueError('Профиль агента Qwen-4 не связан с локальной моделью.')
    config = _json(client, 'GET', '/api/profiles/' + PROFILE)['config']
    if (config.get('model') != 'openai/' + MODEL or config.get('base_url', '').rstrip('/') != BASE_URL
            or config.get('max_input_tokens') != 122880 or config.get('max_output_tokens') != 8192):
        raise ValueError('Проверьте модель и контекст 128K в профиле OpenHands Qwen-4.')
    return {key: config[key] for key in ('model', 'base_url', 'max_input_tokens', 'max_output_tokens')}


def available():
    try:
        # Keep the Canvas session key scoped to Canvas. Inference is a separate local service.
        with httpx.Client(trust_env=False, timeout=3) as inference:
            models = _json(inference, 'GET', BASE_URL + '/models')['data']
            if not any(item.get('id') == MODEL for item in models):
                return False
        with _client(timeout=3) as canvas:
            return bool(_model_config(canvas))
    except (httpx.HTTPError, OSError, AttributeError, KeyError, TypeError, ValueError):
        return False


def _answer(events):
    for event in reversed(events):
        if event.get('source') != 'agent':
            continue
        if event.get('kind') == 'ActionEvent' and event.get('action', {}).get('kind') == 'FinishAction':
            text = event['action'].get('message')
        elif event.get('kind') == 'MessageEvent':
            text = ''.join(block.get('text', '') for block in event['llm_message']['content'] if block.get('type') == 'text')
        else:
            continue
        if text and text.strip():
            text = text.strip()
            fenced = re.fullmatch(r'```(?:json)?\s*(.*?)\s*```', text, re.S)
            text = fenced.group(1) if fenced else text
            # A native final message can end just before the outer object's last brace.
            # Accept that single framing repair only when the JSON decoder consumes the entirety.
            if text.startswith('{'):
                try:
                    json.loads(text)
                except json.JSONDecodeError as error:
                    if error.pos == len(text) and error.msg == "Expecting ',' delimiter":
                        try:
                            json.loads(text + '}')
                        except json.JSONDecodeError:
                            pass
                        else:
                            return text + '}'
            return text
    raise RuntimeError('OpenHands / Qwen4 завершил роль без результата.')


def generate(system, data, schema, *, title='Винзавод · Qwen4', on_conversation=None):
    conversation_id = str(uuid4())
    path = '/api/conversations/' + conversation_id
    work = Path.home() / '.local/share/factory-agent-canvas/state/workspaces' / ('factory-' + conversation_id)
    work.mkdir(mode=0o700, parents=True, exist_ok=False)
    schema = schema or {'type': 'object'}
    if isinstance(data, dict) and set(data) == {'prompt'} and isinstance(data['prompt'], str):
        prompt = data['prompt']
        system += '\nOutput schema: ' + json.dumps(schema, ensure_ascii=False)
    else:
        prompt = ('Schema:\n' + json.dumps(schema, ensure_ascii=False)
                  + '\nInput JSON:\n' + json.dumps(data, ensure_ascii=False))
    created = False
    try:
        with _client() as client:
            # Factory roles return inert JSON. Interactive Canvas tools and reasoning
            # consume the same token/time budget as the source files they must return.
            llm = {
                **_model_config(client),
                'api_key': 'local',  # SDK placeholder for the loopback llama.cpp endpoint
                'timeout': 600,
                'num_retries': 1,
                'reasoning_effort': None,
                'litellm_extra_body': {
                    'chat_template_kwargs': {'reasoning_effort': 'off', 'enable_thinking': False},
                    'response_format': {'type': 'json_schema',
                                        'json_schema': {'name': 'role_result', 'schema': schema}},
                },
            }
            agent = {'kind': 'Agent', 'llm': llm, 'tools': [], 'include_default_tools': [],
                     'system_prompt': system + '\nReturn only a complete JSON object matching the supplied schema.'}
            payload = {'conversation_id': conversation_id, 'agent': agent,
                       'workspace': {'kind':'LocalWorkspace', 'working_dir':str(work)},
                       'conversation_runtime':'local', 'autotitle':False, 'max_iterations':4,
                       'confirmation_policy':{'kind':'AlwaysConfirm'},
                       'initial_message':{'role':'user', 'run':True, 'content':[{'type':'text', 'text':prompt}]}}
            created = True
            record = _json(client, 'POST', '/api/conversations', json=payload)
            if str(UUID(record['id'])) != conversation_id:
                raise RuntimeError('OpenHands вернул другой идентификатор разговора.')
            if on_conversation:
                on_conversation({'conversation_id':conversation_id,'conversation_url':CANVAS + '/conversations/' + conversation_id})
            client.patch(path, json={'title':title}).raise_for_status()
            deadline = monotonic() + TIMEOUT
            while monotonic() < deadline:
                state = _json(client, 'GET', path)['execution_status']
                if state == 'finished':
                    events = _json(client, 'GET', path + '/events/search?limit=100')['items']
                    return _answer(events)
                if state in ('error','stuck','paused','waiting_for_confirmation'):
                    raise RuntimeError('OpenHands / Qwen4 остановил роль (' + state + '). Подробности в разговоре.')
                sleep(1)
            raise TimeoutError('Истекло время выполнения роли OpenHands / Qwen4.')
    except BaseException:
        if created:
            interrupt(conversation_id)
        raise
