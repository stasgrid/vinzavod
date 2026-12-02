"""SDK child process: only a bounded JSON submission tool, no host capabilities."""
import json
import logging
import os
from pathlib import Path
import sys
import tempfile

os.environ.setdefault('OPENHANDS_SUPPRESS_BANNER', '1')
os.environ.setdefault('LITELLM_LOCAL_MODEL_COST_MAP', 'True')
# Narrow file-only task: bounded 8K context, explicitly below general SDK minimum.
os.environ['ALLOW_SHORT_CONTEXT_WINDOWS'] = 'true'

from .adapter import Config, validate_bundle

SYSTEM = '''You generate small dependency-free Python HTTP applications from user requirements.
Your ONLY tool is submit_bundle. It accepts files [{path,content}]. You cannot read files or run commands.
Implement the user's actual requested behavior. Use Python standard library only, no pip dependencies.
Submit app.py and Dockerfile; index.html is optional. No other files. Use complete file contents.
app.py MUST start HTTPServer or ThreadingHTTPServer bound to 0.0.0.0 port 8080 when run.
GET /health MUST return HTTP 200. Use self.end_headers() after headers; BaseHTTPRequestHandler has no self.end() method. Implement a useful root route / as well.
For HTML, embed HTML in app.py or serve index.html relative to app.py.
Dockerfile MUST have exactly this packaging (include COPY index.html only if submitted):
FROM python:3.12-alpine
WORKDIR /app
COPY app.py /app/app.py
EXPOSE 8080
CMD ["python", "app.py"]
Never include RUN, shell scripts, external downloads, installation steps, or other build instructions.
Call submit_bundle with the entire complete bundle now. If rejected, correct and resubmit.
Do not describe code in prose; submit real code. Keep app.py concise, below 150 lines.
'''


def _run_tools(prompt: str, config: Config) -> list[dict]:
    from openhands.sdk import LLM, Action, Agent, Conversation, Observation, TextContent, ToolDefinition
    from openhands.sdk.tool import Tool, ToolExecutor, register_tool
    from pydantic import BaseModel, ConfigDict, Field, SecretStr

    class File(BaseModel):
        model_config = ConfigDict(extra='forbid', strict=True)
        path: str
        content: str

    class SubmitAction(Action):
        files: list[File] = Field(description='Complete app.py, Dockerfile and optional index.html')

    class SubmitObservation(Observation):
        message: str

        @property
        def to_llm_content(self):
            return [TextContent(text=self.message)]

    class SubmitExecutor(ToolExecutor):
        def __init__(self):
            self.files = None
            self.last_error = "No valid tool submission"

        def __call__(self, action, conversation=None):
            try:
                files = validate_bundle([file.model_dump() for file in action.files])
            except ValueError as exc:
                self.last_error = str(exc)
                return SubmitObservation(message=str(exc))
            self.files = files
            if conversation is not None:
                conversation.pause()
            return SubmitObservation(message='Bundle accepted. Generation complete.')

    executor = SubmitExecutor()

    class SubmitBundleTool(ToolDefinition):
        @classmethod
        def create(cls, conv_state=None):
            return [cls(description='Submit a complete generated HTTP application bundle for validation.',
                        action_type=SubmitAction, observation_type=SubmitObservation, executor=executor)]

    # Worker process isolation makes the registry private to this invocation.
    register_tool('FactorySubmitBundle', SubmitBundleTool)
    llm = LLM(model=config.model, base_url=config.base_url, api_key=SecretStr('ollama'),
              api_mode='chat', stream=False, timeout=min(config.timeout, 360), num_retries=0,
              max_input_tokens=8192, max_output_tokens=2500, temperature=0.1,
              native_tool_calling=True, force_string_serializer=True,
              caching_prompt=False, log_completions=False,
              litellm_extra_body={'think': False},
              input_cost_per_token=0, output_cost_per_token=0, usage_id='factory-generation')
    agent = Agent(llm=llm, tools=[Tool(name='FactorySubmitBundle')],
                  include_default_tools=[], system_prompt=SYSTEM, tool_concurrency_limit=1)
    # An empty ephemeral workspace is for SDK bookkeeping only. The model cannot read it.
    with tempfile.TemporaryDirectory(prefix='openhands-sdk-') as directory:
        conversation = Conversation(agent=agent, workspace=directory,
                                    persistence_dir=str(Path(directory) / 'state'),
                                    max_iteration_per_run=config.iterations,
                                    visualizer=None, stuck_detection=True)
        try:
            conversation.send_message(prompt + '\n/no_think')
            conversation.run()
        finally:
            conversation.close()
    if executor.files is None:
        raise RuntimeError('OpenHands reached its turn limit: ' + executor.last_error)
    return executor.files


from .protocol import BUNDLE_SCHEMA, managed_dockerfile

STRUCTURED_SYSTEM = """Write a complete working Python web service implementing the user's request.
Return ONLY JSON: {"files":{"app.py":"complete Python source code"}}.
Optionally include index.html in files, but prefer embedding HTML in app.py.
Use only Python standard library: http.server, json, etc. No pip dependencies.
Bind HTTPServer or ThreadingHTTPServer to 0.0.0.0 port 8080.
GET /health must return HTTP 200. Use self.end_headers() after headers; BaseHTTPRequestHandler has no self.end() method. Implement the requested root page and routes.
Return actual complete Python source with real newlines, not placeholders or explanations.
Do not include Dockerfile. Trusted Docker packaging is supplied separately.
Keep app.py concise, under 80 lines.
"""


def _structured_llm(config: Config):
    from openhands.sdk import LLM
    from pydantic import SecretStr

    if config.provider == 'openai':
        from openhands.sdk.llm.auth.openai import OpenAISubscriptionAuth

        auth = OpenAISubscriptionAuth()
        try:
            credentials = auth.refresh_if_needed_sync()
        except Exception:
            raise SubscriptionLoginRequired from None
        if credentials is None:
            raise SubscriptionLoginRequired
        return auth.create_llm(
            model=config.model.removeprefix('openai/'),
            credentials=credentials,
            api_mode='responses',
            timeout=min(config.timeout, 180),
            num_retries=0,
            log_completions=False,
            usage_id='factory-generation',
        )

    return LLM(model=config.model, base_url=config.base_url, api_key=SecretStr('ollama'),
              api_mode='chat', stream=False, timeout=min(config.timeout, 360), num_retries=0,
              max_input_tokens=8192, max_output_tokens=2500, temperature=0.1,
              native_tool_calling=True, force_string_serializer=True, caching_prompt=False,
              log_completions=False, input_cost_per_token=0, output_cost_per_token=0,
              litellm_extra_body={'format': BUNDLE_SCHEMA, 'think': False}, usage_id='factory-generation')


class SubscriptionLoginRequired(Exception):
    """OpenHands needs its own ChatGPT sign-in."""


def _run_structured(prompt: str, config: Config) -> list[dict]:
    from openhands.sdk import Agent, Conversation, TextContent
    from openhands.sdk.event import MessageEvent

    llm = _structured_llm(config)
    agent = Agent(llm=llm, tools=[], include_default_tools=[], system_prompt=STRUCTURED_SYSTEM)
    messages = []

    def collect(event):
        if isinstance(event, MessageEvent) and event.source == 'agent':
            messages.append(''.join(c.text for c in event.llm_message.content if isinstance(c, TextContent)))

    error = 'No structured response'
    with tempfile.TemporaryDirectory(prefix='openhands-structured-') as directory:
        conversation = Conversation(agent=agent, workspace=directory,
                                    persistence_dir=str(Path(directory) / 'state'), callbacks=[collect],
                                    max_iteration_per_run=1, visualizer=None, stuck_detection=False)
        try:
            for attempt in range(config.iterations):
                messages.clear()
                initial_prompt = prompt + '\n/no_think' if config.provider == 'ollama' else prompt
                conversation.send_message(initial_prompt if attempt == 0 else
                                          'Correct the complete JSON bundle. Validation error: ' + error)
                conversation.run()
                try:
                    if not messages or len(messages[-1].encode('utf-8')) > 768000:
                        raise ValueError('Missing or oversized JSON response')
                    value = json.loads(messages[-1])
                    if not isinstance(value, dict) or set(value) != {'files'}:
                        raise ValueError('Return exactly the files object')
                    if not isinstance(value['files'], dict):
                        raise ValueError('files must be an object keyed by filename')
                    if set(value['files']) - {'app.py', 'index.html'}:
                        raise ValueError('Generate only app.py and optional index.html')
                    files = [{'path':name, 'content':content} for name,content in value['files'].items()]
                    files.append({'path':'Dockerfile', 'content':managed_dockerfile('index.html' in value['files'])})
                    return validate_bundle(files)
                except (ValueError, TypeError, KeyError) as exc:
                    error = 'Invalid JSON response' if isinstance(exc, json.JSONDecodeError) else str(exc)
        finally:
            conversation.close()
    raise RuntimeError('OpenHands reached its turn limit: ' + error)


def run_generation(prompt: str, config: Config) -> list[dict]:
    return _run_structured(prompt, config) if config.mode == 'structured' else _run_tools(prompt, config)


def main():
    logging.disable(logging.CRITICAL)
    path = Path(sys.argv[1])
    try:
        request = json.load(sys.stdin)
        files = run_generation(request['prompt'], Config.from_env())
        result = {'files': files}
    except SubscriptionLoginRequired:
        result = {'error': 'Для модели OpenAI требуется вход в ChatGPT через OpenHands.'}
    except Exception as exc:
        # No SDK traceback/provider error body: either can contain credentials or prompt text.
        result = {'error': str(exc) if isinstance(exc, RuntimeError) and str(exc).startswith('OpenHands reached') else 'OpenHands could not produce a valid bundle (' + type(exc).__name__ + ')'}
    path.write_text(json.dumps(result), encoding='utf-8')


if __name__ == '__main__':
    main()
