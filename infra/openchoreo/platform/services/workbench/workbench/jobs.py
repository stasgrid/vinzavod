"""A single bounded worker executes the same training CLI as native workflows."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys


class Jobs:
    def __init__(self, settings, store):
        self.settings, self.store = settings, store
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='iris-training')

    def submit(self, identifier, seed, n_estimators):
        self.executor.submit(self._run, identifier, seed, n_estimators)

    def _run(self, identifier, seed, n_estimators):
        try:
            self.store.update_job(identifier, 'running')
            env = dict(os.environ)
            env.update({key.upper(): str(value) for key, value in self.settings.model_dump().items()})
            result = subprocess.run([sys.executable, '-m', 'workbench.train', '--seed', str(seed), '--n-estimators', str(n_estimators)],
                                    env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=300, check=True)
            payload = json.loads(result.stdout.strip().splitlines()[-1])
            self.store.update_job(identifier, 'succeeded', run_id=payload['run_id'])
        except Exception:
            self.store.update_job(identifier, 'failed', error='Training failed or exceeded 300 seconds; check MLflow connectivity')

    def close(self):
        self.executor.shutdown(wait=True, cancel_futures=True)
