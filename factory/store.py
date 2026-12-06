"""Durable task state; snapshots are written atomically under a process lock."""
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from factory.model import agent_model_name

STAGES = ['Задача', 'Разработка', 'Ревью', 'Сборка', 'Деплой']
def now():
    return datetime.now(timezone.utc).isoformat()

class Store:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()

    def list(self):
        with self.lock:
            return sorted([json.loads(p.read_text()) for p in self.root.glob('*/task.json')], key=lambda t:t['created_at'], reverse=True)

    def get(self, id):
        if not id.isalnum() or len(id) != 12:
            raise KeyError(id)
        with self.lock:
            try:
                return json.loads((self.root / id / 'task.json').read_text())
            except FileNotFoundError:
                raise KeyError(id)

    def save(self, task):
        with self.lock:
            path = self.root / task['id']
            path.mkdir(exist_ok=True, mode=0o700)
            task['updated_at'] = now()
            tmp = path / 'task.tmp'
            tmp.write_text(json.dumps(task, ensure_ascii=False, indent=2))
            tmp.replace(path / 'task.json')
        return task

    def create(self, title, prompt, slug, model_provider='qwen4', *, execution_mode='swarm', database='ephemeral', status='queued', repository_selection=None, autopilot=False, business_scenario=None):
        task = dict(id=uuid4().hex[:12], title=title, prompt=prompt, slug=slug, status=status, created_at=now(), updated_at=now(), stages=[{'name':n,'status':'complete' if i==0 else 'pending'} for i,n in enumerate(STAGES)], logs=[],files=[],deployments=[],error=None,
                    agent_runtime='kata-clh', agent={'name':'Kata','model':agent_model_name(model_provider)})
        task['model_provider'] = model_provider
        task['execution_mode'] = execution_mode
        task['database'] = database
        task['autopilot'] = autopilot
        if business_scenario is not None:
            task['business_scenario'] = business_scenario
        if repository_selection is not None:
            task['repository_selection'] = repository_selection
        return self.save(task)

    def update(self, id, **fields):
        with self.lock:
            task = self.get(id)
            task.update(fields)
            return self.save(task)

    def log(self, id, stage, message):
        with self.lock:
            task = self.get(id)
            task['logs'].append({'time':now(),'stage':stage,'message':message[-12000:]})
            self.save(task)
