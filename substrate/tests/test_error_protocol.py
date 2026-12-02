import importlib.util
from pathlib import Path
import subprocess
import unittest
import urllib.error

class ErrorProtocolTests(unittest.TestCase):
    def classify(self, body, stage='execute', error=None):
        spec=importlib.util.spec_from_file_location('bridge',Path(__file__).parents[1]/'bridge.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        if error is None:error=urllib.error.HTTPError('http://local',400,'bad',{},None)
        try:
            return module.failure_details(error,stage,body)
        finally:
            if isinstance(error,urllib.error.HTTPError):error.close()

    def test_health_timeout_is_application_failure(self):
        result=self.classify('{"ok":false,"error":"Generated app health check timed out"}')
        self.assertEqual((result['category'],result['code']),('application','health_timeout'))

    def test_app_exit_is_application_failure(self):
        result=self.classify('{"ok":false,"error":"Generated app exited before health check"}')
        self.assertEqual((result['category'],result['code']),('application','app_exited'))

    def test_router_resume_failure_is_runtime_failure(self):
        result=self.classify('error resuming actor factory/check-123')
        self.assertEqual((result['category'],result['code']),('runtime','actor_resume_failed'))

    def test_create_timeout_is_runtime_failure(self):
        result=self.classify(None,'create',subprocess.TimeoutExpired(['cli'],8))
        self.assertEqual((result['category'],result['code']),('runtime','create_timeout'))
