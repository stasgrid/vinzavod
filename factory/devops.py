"""DevOps agent: autonomous release from an approved review to production.

The agent replaces the human gate only when every machine check has passed:
the reviewer role approved the source and Kata confirmed the application starts.
For each promotion it gathers evidence from OpenChoreo and the running
application, asks the model for a go/no-go decision, and never promotes when
the evidence is unhealthy, whatever the model says.
"""
import hashlib
import json

from factory import cluster, kata_runtime, model
from factory.sandbox_checks import MISSING_DOCUMENTS_SCENARIO
from factory.store import now

ROLE = 'devops'
PROMOTIONS = (('development', 'staging'), ('staging', 'production'))
CHECK_LABEL = {'development': 'среду разработки', 'staging': 'стенд'}
RELEASE_LABEL = {'staging': 'Выпуск на стенд', 'production': 'Выпуск в рабочую среду'}
DECISION_SCHEMA = {
    'type': 'object',
    'properties': {
        'decision': {'type': 'string', 'enum': ['promote', 'hold']},
        'reason': {'type': 'string'},
    },
    'required': ['decision', 'reason'],
}
SYSTEM = """You are the DevOps release agent of a software factory running on OpenChoreo.
Decide whether to promote the same immutable ComponentRelease from the source environment to the target.
Promote only when the evidence shows the source deployment is Ready, health and page checks returned HTTP 200
and pods are not restarting. Otherwise hold. Reply in Russian, one short sentence in reason.
Return only JSON: {"decision":"promote"|"hold","reason":"..."}."""


class ReleaseHeld(RuntimeError):
    """The agent stopped a promotion because the evidence was not healthy."""


def source_digest(files):
    """Fingerprint exactly the application files supplied to the guest."""
    sources = {f['path']: f['content'] for f in cluster.validate_files(files) if f['path'] != 'Dockerfile'}
    if 'app.py' not in sources:
        raise ValueError('Нет app.py для проверки в Kata')
    return hashlib.sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()


def kata_verified(task):
    validation = task.get('validation')
    if not isinstance(validation, dict) or not (
        validation.get('runtime') == kata_runtime.RUNTIME and validation.get('ok') is True
        and validation.get('health_status') == 200 and validation.get('root_status') == 200
        and validation.get('sandbox_id')
    ):
        return False
    if task.get('business_scenario') == MISSING_DOCUMENTS_SCENARIO:
        check = validation.get('business_check')
        if (not isinstance(check, dict) or check.get('passed') is not True
                or check.get('actual_kopecks') != 300000 or check.get('expected_kopecks') != 300000
                or check != task.get('harness', {}).get('business_check')):
            return False
    try:
        return validation.get('sha256') == source_digest(task.get('files'))
    except (ValueError, KeyError, TypeError):
        return False


def legacy_validation(task):
    """An earlier successful check permits submitting old sources for fresh Kata validation."""
    validation = task.get('validation')
    return (task.get('business_scenario') != MISSING_DOCUMENTS_SCENARIO
            and task.get('agent_runtime') != kata_runtime.RUNTIME and isinstance(validation, dict)
            and validation.get('ok') is True and validation.get('health_status') == 200
            and validation.get('runtime') in ('e2b', 'agent-substrate-gvisor')
            and (validation['runtime'] != 'e2b' or bool(validation.get('sandbox_id'))))


def gate_errors(task):
    """Machine checks that must pass before the agent may approve a build."""
    errors = []
    if task.get('status') != 'review':
        errors.append('задача не на этапе ревью')
    if not kata_verified(task):
        errors.append('нет проверки текущих исходников в Kata')
    reviewer = next((r for r in task.get('swarm') or [] if r.get('id') == 'reviewer'), None)
    if task.get('execution_mode') == 'swarm' and (not reviewer or reviewer.get('status') != 'done'):
        errors.append('проверяющий не одобрил исходный код')
    if not any(f.get('path') == 'app.py' for f in task.get('files') or []):
        errors.append('нет app.py')
    return errors


def evidence(task, environment):
    """Observed state of one environment: OpenChoreo binding, pods and recorded checks."""
    deployment = next((d for d in task.get('deployments', []) if d['environment'] == environment), None)
    if not deployment:
        return {'environment': environment, 'deployed': False}
    name = task['component']
    facts = {
        'environment': environment,
        'deployed': deployment.get('status') == 'running',
        'release': deployment.get('release'),
        'checks': [f"{c['name']}: HTTP {c['status']}" for c in deployment.get('checks', [])],
        'tests_passed': deployment.get('tests_passed') is True,
    }
    try:
        facts['release_binding_ready'] = cluster.ready(cluster.get('releasebinding', f'{name}-{environment}'))
    except Exception as error:
        facts['release_binding_ready'] = False
        facts['release_binding_error'] = str(error)[:200]
    try:
        pods = json.loads(cluster.kube('get', 'pods', '-n', deployment['namespace'],
                                       '-l', 'openchoreo.dev/component=' + name, '-o', 'json'))['items']
        statuses = [s for p in pods for s in p.get('status', {}).get('containerStatuses', [])]
        facts['pods_ready'] = sum(1 for s in statuses if s.get('ready'))
        facts['pod_restarts'] = sum(s.get('restartCount', 0) for s in statuses)
    except Exception as error:
        facts['pods_ready'] = 0
        facts['pods_error'] = str(error)[:200]
    try:
        facts['live_health'] = 200 if cluster.health(deployment['namespace'], name) is not None else 'error'
    except Exception as error:
        facts['live_health'] = 'error'
        facts['live_health_error'] = str(error)[:200]
    return facts


def healthy(facts):
    return (facts.get('deployed') and facts.get('tests_passed') and facts.get('release_binding_ready')
            and facts.get('pods_ready', 0) > 0 and facts.get('pod_restarts', 0) < 3
            and facts.get('live_health') == 200)


def decide(provider, source, target, facts):
    """Model decision constrained by policy: unhealthy evidence always holds."""
    policy_ok = bool(healthy(facts))
    try:
        raw = model.complete(provider, SYSTEM, {'source': source, 'target': target, 'evidence': facts},
                             local_tokens=160, schema=DECISION_SCHEMA)
        verdict = json.loads(raw)
        decision, reason = verdict['decision'], str(verdict['reason']).strip()[:300]
        if decision not in ('promote', 'hold') or not reason:
            raise ValueError
        by = 'model'
    except Exception:
        decision = 'promote' if policy_ok else 'hold'
        reason = ('Проверки среды пройдены.' if policy_ok
                  else 'Проверки предыдущей среды не пройдены.')
        by = 'policy'
    if decision == 'promote' and not policy_ok:
        decision, reason, by = 'hold', 'Политика выпуска: доказательства не подтверждают здоровье среды. ' + reason, 'policy'
    return {'decision': decision, 'reason': reason, 'by': by}


class DevOpsAgent:
    def __init__(self, pipeline):
        self.pipeline = pipeline
        self.store = pipeline.store

    def notify(self, task_id, status, **fields):
        with self.store.lock:
            task = self.store.get(task_id)
            roles = [r for r in task.get('swarm') or [] if r.get('id') != ROLE]
            roles.append({'id': ROLE, 'status': status, **fields})
            self.store.update(task_id, swarm=roles)

    def record(self, task_id, step, **fields):
        with self.store.lock:
            task = self.store.get(task_id)
            decisions = task.get('devops', [])
            decisions.append({'time': now(), 'step': step, **fields})
            self.store.update(task_id, devops=decisions)
        self.store.log(task_id, ROLE, f"DevOps-агент · {step}: {fields.get('reason', '')}".strip())

    def deploy(self, task_id, environment, step):
        """Deploy through the pipeline and keep the per-environment error the portal and /deploy rely on."""
        try:
            step(task_id, environment)
        except Exception as error:
            with self.store.lock:
                errors = self.store.get(task_id).get('deployment_errors', {})
                errors[environment] = str(error)
                self.store.update(task_id, deployment_errors=errors)
            raise

    def run(self, task_id):
        """Approve, build and promote. Returns False when the gate holds the task in review."""
        task = self.store.get(task_id)
        errors = gate_errors(task)
        if errors:
            reason = 'Автоодобрение невозможно: ' + '; '.join(errors) + '. Задача ждёт решения оператора.'
            self.record(task_id, 'Одобрение сборки', decision='hold', by='policy', reason=reason)
            self.notify(task_id, 'failed', summary=reason[:300])
            return False
        self.notify(task_id, 'running', summary='Одобряет сборку')
        try:
            self.record(task_id, 'Одобрение сборки', decision='approve', by='policy',
                        reason='Исходники прошли ревью и проверку запуска в Kata.')
            self.store.update(task_id, status='building', approved_at=now(), approved_by='devops-agent')
            self.notify(task_id, 'running', summary='Сборка и выпуск в среду разработки')
            self.deploy(task_id, 'development', self.pipeline.build_and_deploy)
            for source, target in PROMOTIONS:
                self.notify(task_id, 'running', summary=f'Проверяет {CHECK_LABEL[source]}')
                facts = evidence(self.store.get(task_id), source)
                verdict = decide(task.get('model_provider', 'ollama'), source, target, facts)
                self.record(task_id, RELEASE_LABEL[target], evidence=facts, **verdict)
                if verdict['decision'] != 'promote':
                    raise ReleaseHeld(f'{RELEASE_LABEL[target]} остановлен: {verdict["reason"]}')
                self.notify(task_id, 'running', summary=RELEASE_LABEL[target])
                self.deploy(task_id, target, self.pipeline.deploy)
            final = evidence(self.store.get(task_id), 'production')
            if not healthy(final):
                self.record(task_id, 'Рабочая среда', decision='hold', by='policy', evidence=final,
                            reason='Рабочая среда не прошла проверку после выпуска.')
                raise ReleaseHeld('Рабочая среда не прошла проверку после выпуска.')
            self.record(task_id, 'Рабочая среда', decision='done', by='policy', evidence=final,
                        reason='Один ComponentRelease во всех трёх средах.')
            self.notify(task_id, 'done', summary='Выпущено в рабочую среду')
            return True
        except Exception as error:
            self.notify(task_id, 'failed', summary=str(error)[:300])
            raise
