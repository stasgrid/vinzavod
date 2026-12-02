import importlib.util
from pathlib import Path
import unittest

class EvidenceTests(unittest.TestCase):
    def check(self, value):
        spec=importlib.util.spec_from_file_location('bridge',Path(__file__).parents[1]/'bridge.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        return module.checked_evidence(value)

    def test_rejects_false_or_non_substrate_evidence(self):
        for value in ({'ok':False,'health_status':200,'runtime':'agent-substrate-gvisor'},
                      {'ok':True,'health_status':200},
                      {'ok':True,'health_status':500,'runtime':'agent-substrate-gvisor'}):
            with self.assertRaises(RuntimeError):self.check(value)

    def test_accepts_real_runtime_evidence(self):
        value={'ok':True,'health_status':200,'runtime':'agent-substrate-gvisor','files':[]}
        self.assertEqual(self.check(value),value)
