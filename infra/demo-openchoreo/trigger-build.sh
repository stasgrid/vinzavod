#!/bin/sh
# Usage: ./trigger-build.sh <component> [commit]  — creates a WorkflowRun from the component's workflow config
# (the same thing the console's "Build" button does). Requires python3.
set -e
C=$1; COMMIT=${2:-}
K="docker exec -i k3d-openchoreo-server-0 kubectl"
$K get component "$C" -o json | python3 -c '
import json,sys,time
c=json.load(sys.stdin); commit=sys.argv[1]
wf=c["spec"]["workflow"]; p=json.loads(json.dumps(wf.get("parameters",{})))
if commit: p.setdefault("repository",{}).setdefault("revision",{})["commit"]=commit
print(json.dumps({"apiVersion":"openchoreo.dev/v1alpha1","kind":"WorkflowRun",
 "metadata":{"name":"%s-build-%d"%(c["metadata"]["name"],int(time.time())),"namespace":"default",
  "labels":{"openchoreo.dev/component":c["metadata"]["name"],"openchoreo.dev/project":c["spec"]["owner"]["projectName"]}},
 "spec":{"workflow":{"kind":wf.get("kind","ClusterWorkflow"),"name":wf["name"],"parameters":p}}}))' "$COMMIT" | $K create -f -
