"""Import a genuine SDK example with original evidence; never simulate generation."""
import json
from pathlib import Path
from factory.store import Store
from factory.cluster import validate_files
from factory.pipeline import Pipeline
from factory.repository import record_changes

root=Path(__file__).resolve().parents[1]
result=json.loads((root/'agent_runtime/examples/result.json').read_text())
assert result['name']=='OpenHands' and result['validation']['runtime']=='agent-substrate-gvisor' and result['validation']['health_status']==200
store=Store(root/'data')
task=store.create('AI-сервис · проверенный запуск OpenHands',(root/'agent_runtime/examples/hello-prompt.txt').read_text(),'verified-hello',execution_mode='single')
files=[f for f in validate_files(result['files']) if f['path']!='Dockerfile']
files.append({'path':'Dockerfile','content':Pipeline.dockerfile(task)})
workspace=store.root/task['id']/'workspace';workspace.mkdir()
for file in files:(workspace/file['path']).write_text(file['content'])
repository=record_changes(workspace,task['id'])
task.update(status='review',files=files,agent_runtime=result['validation']['runtime'],agent={'name':result['name'],'model':result['model']},validation=result['validation'],repository=repository,imported_from='agent_runtime/examples/result.json')
for i,s in enumerate(task['stages']):s['status']='complete' if i<2 else 'running' if i==2 else 'pending'
store.save(task)
store.log(task['id'],'agent','Импортирован настоящий результат проверочного запуска OpenHands. Генерация не повторялась; исходники и исходное свидетельство Substrate сохранены.')
store.log(task['id'],'agent','Substrate/gVisor: '+result['validation']['actor']+'; /health HTTP 200')
(root/'docs/verified-example-task-id.txt').write_text(task['id'])
print(task['id'])
