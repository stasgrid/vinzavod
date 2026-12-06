#!/usr/bin/env python3
"""Run real sequential fresh-actor checks; no generated code executes here."""
import json
from pathlib import Path
import subprocess
import time

ROOT=Path(__file__).resolve().parent
payload=(ROOT/'logs/smoke-payload.json').read_text()
results=[]
for index in range(5):
    start=time.monotonic()
    attempt=subprocess.run(['/usr/bin/python3',str(ROOT/'validate.py')],input=payload,text=True,capture_output=True,timeout=30)
    try:evidence=json.loads(attempt.stdout)
    except ValueError:evidence={}
    passed=attempt.returncode==0 and evidence.get('ok') is True and evidence.get('health_status')==200 and evidence.get('runtime')=='agent-substrate-gvisor'
    item={'index':index+1,'passed':passed,'elapsed_seconds':round(time.monotonic()-start,3),'exit':attempt.returncode,'actor':evidence.get('actor'),'stderr':attempt.stderr.strip()}
    results.append(item)
    (ROOT/'logs/stress-validation.json').write_text(json.dumps({'passed':False,'results':results},indent=2))
    print(json.dumps(item),flush=True)
    if not passed:raise SystemExit(1)
assert len({item['actor'] for item in results})==5
(ROOT/'logs/stress-validation.json').write_text(json.dumps({'passed':True,'unique_actors':5,'results':results},indent=2))
