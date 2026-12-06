import importlib.util
from pathlib import Path
import unittest

SPEC = importlib.util.spec_from_file_location('actor_server', Path(__file__).parents[1] / 'runtime/server.py')

class PayloadTests(unittest.TestCase):
    def validate(self, files):
        module = importlib.util.module_from_spec(SPEC)
        SPEC.loader.exec_module(module)
        return module.validate_files(files)

    def test_rejects_escape_and_duplicate(self):
        for files in ([{'path':'../app.py','content':'x'}], [{'path':'app.py','content':'x'}]*2):
            with self.assertRaises(ValueError): self.validate(files)

    def test_requires_app_and_limits_size(self):
        for files in ([], [{'path':'index.html','content':'x'}], [{'path':'app.py','content':'x'*100000}]):
            with self.assertRaises(ValueError): self.validate(files)

    def test_preserves_valid_files(self):
        files=[{'path':'app.py','content':'print(1)'},{'path':'index.html','content':'<p>demo</p>'}]
        self.assertEqual(self.validate(files),files)
