import importlib.util
from pathlib import Path
import json
import tempfile
import unittest

class DiagnosticTests(unittest.TestCase):
    def test_each_attempt_replaces_stale_error_with_actor_stage_and_timestamp(self):
        spec=importlib.util.spec_from_file_location('bridge',Path(__file__).parents[1]/'bridge.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            module.ROOT=Path(directory);(module.ROOT/'logs').mkdir()
            target=module.ROOT/'logs/last-actor-error.json'
            target.write_text('old error resuming actor')
            module.record_attempt('check-new','create','running')
            result=json.loads(target.read_text())
            self.assertEqual(result['actor'],'check-new')
            self.assertEqual(result['stage'],'create')
            self.assertEqual(result['status'],'running')
            self.assertIn('timestamp',result)
            module.record_attempt('check-new','complete','success')
            self.assertEqual(json.loads(target.read_text())['status'],'success')
