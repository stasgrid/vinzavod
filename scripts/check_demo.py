"""Read-only verification of the actual deployed demo, no synthetic task responses."""
import argparse
import json
from pathlib import Path
import httpx


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('task_id')
    parser.add_argument('--output',default='docs/VERIFICATION.json')
    args=parser.parse_args()
    with httpx.Client(trust_env=False,timeout=30) as client:
        status=client.get('http://127.0.0.1:8787/api/status');status.raise_for_status()
        components=status.json()['components']
        assert all(c['status']=='ready' for c in components),components
        response=client.get('http://127.0.0.1:8787/api/tasks/'+args.task_id);response.raise_for_status()
        task=response.json()
        assert task['status']=='running',task.get('error')
        assert task['agent']['name']=='OpenHands'
        evidence=task['validation']
        assert evidence['runtime']=='agent-substrate-gvisor' and evidence['health_status']==200 and evidence['actor']
        diff=client.get(f'http://127.0.0.1:8787/api/tasks/{args.task_id}/diff');diff.raise_for_status()
        assert 'app.py' in diff.json()['diff']
        deployments=[]
        for d in task['deployments']:
            host=f'{args.task_id}-{d["environment"]}.localhost:8788'
            health=client.get('http://127.0.0.1:8788/health',headers={'Host':host});health.raise_for_status()
            page=client.get('http://127.0.0.1:8788/',headers={'Host':host});page.raise_for_status()
            deployments.append({'environment':d['environment'],'release':d['release'],'health_status':health.status_code,'health_body':health.text,'root_status':page.status_code,'root_bytes':len(page.content),'url':'http://'+host+'/'})
        assert {d['environment'] for d in deployments}=={'development','staging','production'}
        assert len({d['release'] for d in deployments})==1
        result={'verified_at':__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),'task_id':args.task_id,'agent':task['agent'],'validation':{k:v for k,v in evidence.items() if k!='files'},'components':[{'name':c['name'],'status':c['status']} for c in components],'deployments':deployments,'remote_internet_test':'deferred by user'}
        Path(args.output).write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
        print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
