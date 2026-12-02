"""Records the Python engine's responses for the S4 parity test.

The Python engine is the oracle until it is retired. Run from the repo root:
  rust/bins/factory-engine/tests/parity/record.sh
"""
import base64
import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from factory.app import create_app

data, out = Path(sys.argv[1]), Path(sys.argv[2])
requests = json.loads(sys.argv[3])
client = TestClient(create_app(data_dir=data, start_workers=False), base_url='http://127.0.0.1')
out.mkdir(parents=True, exist_ok=True)
for name, path in requests:
    response = client.get(path)
    record = {
        'path': path,
        'status': response.status_code,
        'content_type': response.headers.get('content-type'),
        'content_disposition': response.headers.get('content-disposition'),
        'body_base64': base64.b64encode(response.content).decode(),
    }
    (out / f'{name}.json').write_text(json.dumps(record, ensure_ascii=False, indent=1) + '\n')
print(f'recorded {len(requests)} responses into {out}')
