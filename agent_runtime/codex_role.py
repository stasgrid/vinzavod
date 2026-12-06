"""One text-only OpenHands conversation per role, delegated to Codex through ACP."""
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import shutil
import stat
import sys
from uuid import UUID


CANVAS = 'http://127.0.0.1:8791'


def _session_key():
    path = Path.home() / '.openhands/agent-canvas/api-key.txt'
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('Недоступен ключ локального Agent Canvas')
        key = stream.read(4097).decode('ascii').strip()
        if not key or len(key) > 4096 or not key.isprintable() or ' ' in key:
            raise ValueError('Некорректный ключ локального Agent Canvas')
        return key


def _canvas_request(method, path, *, authenticated=False):
    # Fixed loopback endpoint. Never forward a session header to a redirect or proxy.
    client = HTTPConnection('127.0.0.1', 8791, timeout=2)
    try:
        headers = {'X-Session-API-Key':_session_key()} if authenticated else {}
        client.request(method, path, headers=headers)
        with client.getresponse() as response:
            if response.status != 200:
                raise ValueError('Agent Canvas вернул HTTP ' + str(response.status))
            return json.loads(response.read(4096))
    finally:
        client.close()


def canvas_ready():
    try:
        return (_canvas_request('GET', '/ready').get('status') == 'ready' and
                type(_canvas_request('GET', '/api/conversations/count', authenticated=True)) is int)
    except (OSError, ValueError, HTTPException, AttributeError):
        return False


def interrupt(conversation_id):
    try:
        _canvas_request('POST', '/api/conversations/' + str(UUID(conversation_id)) + '/interrupt', authenticated=True)
    except (OSError, ValueError, HTTPException):
        pass


def adapter():
    return Path(os.environ.get('FACTORY_CODEX_ACP', Path.home() / '.local/share/vinzavod-runtime/node_modules/@agentclientprotocol/codex-acp/dist/index.js'))


def main():
    from openhands.sdk import Conversation, Workspace
    from openhands.sdk.agent import ACPAgent
    from openhands.sdk.tool.builtins.finish import FinishAction

    request = json.load(sys.stdin)
    config = json.dumps({'sandbox_mode':'read-only','approval_policy':'never','web_search':'disabled'})
    command = ['/usr/bin/env', 'CODEX_PATH=' + request['codex'], 'CODEX_CONFIG=' + config,
               shutil.which('node') or '/usr/bin/node', str(adapter())]
    agent = ACPAgent(acp_command=command, acp_server='codex', acp_model=request['model'], acp_effort='low',
                     acp_session_mode='read-only', acp_startup_timeout=45, acp_prompt_timeout=180)
    prompt = (request['system'] + '\nReturn only JSON conforming to this schema. Do not use tools.\n'
              + json.dumps(request['schema']) + '\nInput JSON:\n' + json.dumps(request['data'], ensure_ascii=False))
    answer = Path(sys.argv[1])
    conversation_id = UUID(request['conversation_id'])
    # Canvas can inspect the role workspace after the stream ends or the service restarts.
    directory = Path.home() / '.local/share/factory-agent-canvas/state/workspaces' / ('factory-' + conversation_id.hex)
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    workspace = Workspace(host=CANVAS, working_dir=str(directory), api_key=_session_key())
    conversation = Conversation(agent=agent, workspace=workspace, conversation_id=conversation_id,
                                delete_on_close=False, max_iteration_per_run=2, visualizer=None)
    try:
        # The remote conversation and its native events now exist in Canvas.
        answer.with_name('created').touch()
        conversation.set_title(request['title'])
        conversation.send_message(prompt)
        conversation.run()
        for event in reversed(list(conversation.state.events)):
            action = getattr(event, 'action', None)
            if isinstance(action, FinishAction) and action.message:
                text = action.message.strip()
                if text.startswith('```json\n') and text.endswith('\n```'):
                    text = text[8:-4]
                answer.write_text(text, encoding='utf-8')
                return
        raise RuntimeError('OpenHands conversation finished without a result')
    finally:
        conversation.close()


if __name__ == '__main__':
    main()
