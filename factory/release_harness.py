"""Task-store and build adapters for the fixed Rust release workflow."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import signal
from time import monotonic
from uuid import uuid4

from factory.devops import gate_errors, source_digest
from factory.sandbox_checks import MISSING_DOCUMENTS_SCENARIO, missing_documents_result
from factory.store import now


def executable():
    return Path(os.environ.get('FACTORY_HARNESS_BIN', Path(__file__).resolve().parents[1] / 'rust/target/release/factory-harness'))


def agent_python():
    return Path(os.environ.get('FACTORY_AGENT_PYTHON', Path(__file__).resolve().parents[1] / '.venv-agent/bin/python'))


def readiness():
    from agent_runtime.codex_role import canvas_ready
    from factory import kata_runtime
    return {'installed':os.access(executable(), os.X_OK), 'openhands':canvas_ready(),
            'kata_ready_replicas':kata_runtime.readiness()['ready_replicas']}


def generate_role(system, data, schema, *, title='Винзавод · Codex', on_conversation=None):
    from agent_runtime import codex_role
    from factory import model
    if not codex_role.canvas_ready():
        raise RuntimeError('Локальный OpenHands Agent Canvas недоступен или не принял ключ сеанса')
    conversation_id = str(uuid4())
    with tempfile.TemporaryDirectory(prefix='factory-answer-') as directory:
        answer = Path(directory) / 'answer.json'
        created = Path(directory) / 'created'
        with subprocess.Popen([str(agent_python()), '-m', 'agent_runtime.codex_role', str(answer)],
                              cwd=Path(__file__).resolve().parents[1], start_new_session=True,
                              stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as worker:
            request = {'system':system, 'data':data, 'schema':schema, 'model':model.codex_name(),
                       'codex':model.codex_binary(), 'conversation_id':conversation_id, 'title':title}
            payload = json.dumps(request).encode()
            deadline = monotonic() + model.CODEX_TIMEOUT
            announced = False
            try:
                while True:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise TimeoutError('Истекло время ответа OpenHands / Codex')
                    try:
                        worker.communicate(payload, timeout=remaining if announced else min(0.5, remaining))
                    except subprocess.TimeoutExpired:
                        pass
                    payload = None
                    if not announced and created.is_file():
                        if on_conversation is not None:
                            on_conversation({'conversation_id':conversation_id,
                                             'conversation_url':codex_role.CANVAS + '/conversations/' + conversation_id})
                        announced = True
                    if worker.returncode is not None:
                        break
            except BaseException:
                if worker.poll() is None:
                    os.killpg(worker.pid, signal.SIGKILL)
                    worker.wait()
                codex_role.interrupt(conversation_id)
                raise
        if worker.returncode or not answer.exists():
            if not announced:
                raise RuntimeError('Agent Canvas не смог создать разговор OpenHands / Codex')
            raise RuntimeError('OpenHands / Codex не вернул результат роли. Подробности в разговоре Agent Canvas')
        return answer.read_text(encoding='utf-8')


def run(pipeline, task_id, generate):
    store = pipeline.store
    state = store.get(task_id)['harness']
    prepared = None

    def step(name):
        nonlocal prepared
        if name == 'generate':
            if generate:
                prepared = pipeline.prepare_generation(task_id)
            task = store.get(task_id)
            return {'mode':task['execution_mode'], 'model':task['agent']['model'],
                    'roles':[r['id'] for r in task.get('swarm', []) if r['status'] == 'done']}
        if name == 'kata':
            if prepared is not None:
                pipeline.finish_generation(task_id, *prepared)
            task = store.get(task_id)
            check_document = task.get('business_scenario') == MISSING_DOCUMENTS_SCENARIO
            if check_document:
                # Never reuse an earlier functional observation for a new release run.
                state.pop('kata', None)
                state.pop('business_check', None)
                store.update(task_id, harness=state)
                try:
                    validation = pipeline.validate_task_sources(task_id, task['files'], check_missing_documents=True)
                except Exception:
                    state['business_check'] = missing_documents_result()
                    raise
                with store.lock:
                    current = store.get(task_id)
                    if validation['sha256'] != source_digest(current['files']):
                        state['business_check'] = missing_documents_result()
                        raise RuntimeError('Исходники изменились во время проверки Kata')
                    state['business_check'] = validation['business_check']
                    store.update(task_id, validation=validation, harness=state)
            else:
                validation = pipeline.verify_for_build(task_id)['validation']
            state['kata'] = {**validation, 'health':validation['health_status'], 'root':validation['root_status']}
            if check_document:
                check = state['business_check']
                actual = check['actual_kopecks']
                observed = 'нет результата' if actual is None else f'{actual} коп.'
                store.log(task_id, 'test', f"Kata · POST /api/reconcile. Ожидалось {check['expected_kopecks']} коп., получено: {observed}")
                if not check['passed']:
                    raise RuntimeError('POST /api/reconcile не подтвердил строку документа с расхождением 3 000,00 ₽')
            return state['kata']
        if name == 'release':
            task = store.get(task_id)
            if errors := gate_errors(task):
                raise RuntimeError('; '.join(errors))
            if task['validation']['sha256'] != state['kata']['sha256']:
                raise RuntimeError('Исходники изменились после проверки Kata')
            store.update(task_id, approved_at=now(), status='building')
            pipeline.build_and_deploy(task_id, 'development')
            deployment = next(d for d in store.get(task_id)['deployments'] if d['environment'] == 'development')
            if deployment['status'] != 'running':
                raise RuntimeError('OpenChoreo не подтвердил готовность приложения')
            return {k:deployment[k] for k in ('environment','release','url')}
        raise RuntimeError('Неизвестный шаг harness')

    try:
        with subprocess.Popen([str(executable()), task_id], text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as runner:
            try:
                for line in runner.stdout:
                    message = json.loads(line)
                    if 'execution' in message:
                        state['execution'] = message['execution']
                        break
                    name = message['step']
                    state['step'] = name
                    store.update(task_id, harness=state)
                    try:
                        reply = {'result':step(name)}
                    except Exception as exc:
                        reply = {'error':str(exc)}
                    store.update(task_id, harness=state)
                    runner.stdin.write(json.dumps(reply) + '\n')
                    runner.stdin.flush()
                if runner.wait(timeout=10) or state.get('execution', {}).get('status') != 'succeeded':
                    raise RuntimeError(state.get('execution', {}).get('error') or 'Работа harness прервана')
            finally:
                if runner.poll() is None:
                    runner.kill()
        state['status'] = 'succeeded'
    except Exception as exc:
        state.update(status='failed', error=str(exc))
        raise
    finally:
        state['finished_at'] = now()
        store.update(task_id, harness=state)
