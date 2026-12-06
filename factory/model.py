"""Text-only model requests. Model credentials stay on the factory host."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
from threading import RLock
from urllib.parse import urlsplit

import httpx

from agent_runtime import qwen_role


_local_generation = RLock()
ATTEMPTS = 3
RETRY_DELAY = 10


def _transient(error):
    """A dropped connection or gateway error while the model runtime restarts, not a slow answer."""
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in (502, 503)
    return isinstance(error, httpx.TransportError) and not isinstance(error, httpx.TimeoutException)


def generation_slot(provider):
    """Wait for local inference capacity outside the sandbox lifetime."""
    return _local_generation if provider in ('ollama', 'qwen4') else nullcontext()


CODEX_TIMEOUT = 600


def codex_binary():
    configured = os.environ.get('FACTORY_CODEX_BIN')
    candidates = [configured] if configured else [shutil.which('codex'), str(Path.home() / '.npm-global/bin/codex')]
    return next((c for c in candidates if c and Path(c).is_file() and os.access(c, os.X_OK)), None)


def codex_name():
    if name := os.environ.get('FACTORY_CODEX_MODEL'):
        return name
    try:
        return tomllib.loads((Path.home() / '.codex/config.toml').read_text()).get('model') or 'codex'
    except (OSError, ValueError):
        return 'codex'


def codex_available():
    return codex_binary() is not None and (Path.home() / '.codex/auth.json').is_file()


def _strict_schema(schema):
    """OpenAI strict structured outputs need closed objects with every property required."""
    if isinstance(schema, dict):
        if schema.get('type') == 'object':
            properties = schema.get('properties')
            if (not isinstance(properties, dict) or schema.get('additionalProperties') is not False
                    or set(schema.get('required', [])) != set(properties)):
                return False
        return all(_strict_schema(value) for value in schema.values())
    if isinstance(schema, list):
        return all(_strict_schema(value) for value in schema)
    return True


def _codex_complete(system, data, schema):
    binary = codex_binary()
    if not binary:
        raise RuntimeError('Codex CLI не найден на сервере фабрики.')
    prompt = (system + '\n\nInput JSON:\n' + json.dumps(data, ensure_ascii=False) +
              '\n\nAnswer directly without running commands. Return only the JSON object.')
    effort = os.environ.get('FACTORY_CODEX_EFFORT', 'low')
    # An empty working directory keeps the factory sources out of the agent's context.
    with tempfile.TemporaryDirectory(prefix='factory-codex-') as workdir:
        output = Path(workdir) / 'answer.json'
        args = [binary, 'exec', '--ephemeral', '--skip-git-repo-check', '--sandbox', 'read-only',
                '-c', f'model_reasoning_effort={effort}', '-o', str(output)]
        if schema and _strict_schema(schema):
            schema_file = Path(workdir) / 'schema.json'
            schema_file.write_text(json.dumps(schema))
            args += ['--output-schema', str(schema_file)]
        if name := os.environ.get('FACTORY_CODEX_MODEL'):
            args += ['-m', name]
        try:
            result = subprocess.run(args + [prompt], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, cwd=workdir, timeout=CODEX_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise RuntimeError('Модель не успела завершить работу. Упростите задачу или выберите другую модель.') from None
        if result.returncode or not output.is_file():
            raise RuntimeError('Модель не вернула ответ для агента. Проверьте подключение и повторите запуск.')
        content = output.read_text(encoding='utf-8').strip()
    fenced = re.fullmatch(r'```(?:json)?\s*(.*?)\s*```', content, re.S)
    return fenced.group(1) if fenced else content


def local_name():
    return os.environ.get('FACTORY_LLM_MODEL', 'qwen3:4b-instruct').removeprefix('openai/')


def openai_name():
    return os.environ.get('FACTORY_OPENAI_MODEL', 'gpt-5.4-mini')


def agent_model_name(provider):
    if provider == 'qwen4':
        return 'openai/' + qwen_role.MODEL
    if provider == 'codex':
        return f'codex/{codex_name()}'
    return f'openai/{openai_name()}' if provider == 'openai' else local_name()


def openai_configured():
    return bool(os.environ.get('OPENAI_API_KEY', '').strip())


def _local_base():
    url = urlsplit(os.environ.get('FACTORY_LLM_BASE_URL', 'http://127.0.0.1:11436/v1'))
    if (url.scheme != 'http' or url.hostname not in ('localhost', '127.0.0.1', '::1')
            or url.username or url.password or url.query or url.fragment
            or url.path.rstrip('/') not in ('', '/v1')):
        raise ValueError('Укажите локальный адрес подключения Ollama.')
    return f'http://{url.netloc}'


def local_available():
    try:
        with httpx.Client(trust_env=False, timeout=4) as client:
            response = client.get(_local_base() + '/v1/models')
            response.raise_for_status()
            return any(item.get('id') == local_name() for item in response.json()['data'])
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError):
        return False


def _request(provider, url, payload, headers):
    # The local CPU runner has one inference slot. Queue before starting the HTTP timeout.
    timeout = 900 if provider == 'ollama' else 105
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with generation_slot(provider), httpx.Client(trust_env=False, timeout=timeout) as client:
                with client.stream('POST', url, json=payload, headers=headers) as response:
                    response.raise_for_status()
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        if len(raw) + len(chunk) > 1_000_000:
                            raise ValueError('Model output too large')
                        raw.extend(chunk)
            return raw
        except httpx.HTTPError as error:
            if attempt == ATTEMPTS or not _transient(error):
                raise
            time.sleep(RETRY_DELAY)


def complete(provider, system, data, *, local_tokens=1800, schema=None):
    if provider == 'qwen4':
        with generation_slot(provider):
            return qwen_role.generate(system, data, schema)
    if provider == 'codex':
        return _codex_complete(system, data, schema)
    payload = {
        'messages': [
            {'role': 'system', 'content': system},
            {'role': 'user', 'content': json.dumps(data, ensure_ascii=False, separators=(',', ':'))},
        ],
        'stream': False,
    }
    headers = {}
    if provider == 'ollama':
        url = _local_base() + '/api/chat'
        # llama.cpp otherwise starts one thread per host core and is throttled by the pod CPU limit;
        # keeping the model loaded avoids re-reading ~2.5 GB from disk for every role.
        payload.update(model=local_name(), format=schema or 'json', think=False,
                       keep_alive=os.environ.get('FACTORY_LLM_KEEP_ALIVE', '15m'),
                       options={'num_ctx':5120, 'num_predict':local_tokens,
                                'num_thread':int(os.environ.get('FACTORY_LLM_THREADS', '4'))})
    elif provider == 'openai':
        token = os.environ.get('OPENAI_API_KEY', '').strip()
        if not token:
            raise RuntimeError('Подключите OpenAI API или выберите локальную модель.')
        url = 'https://api.openai.com/v1/chat/completions'
        headers['Authorization'] = 'Bearer ' + token
        payload.update(model=openai_name(), response_format={'type': 'json_object'}, max_completion_tokens=6500,
                       store=False)
    else:
        raise ValueError('Модель не поддерживается.')

    try:
        raw = _request(provider, url, payload, headers)
        result = json.loads(raw)
        message = result['message'] if provider == 'ollama' else result['choices'][0]['message']
        content = message['content']
        if not isinstance(content, str) or not content or message.get('tool_calls'):
            raise ValueError('Invalid model message')
        return content
    except httpx.TimeoutException:
        raise RuntimeError('Модель не успела завершить работу. Упростите задачу или выберите другую модель.') from None
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError):
        raise RuntimeError('Модель не вернула ответ для агента. Проверьте подключение и повторите запуск.') from None
