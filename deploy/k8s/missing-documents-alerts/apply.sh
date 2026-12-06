#!/usr/bin/env bash
set -euo pipefail

component_uid=$(kubectl -n default get component missing-documents-e7043e -o jsonpath='{.metadata.uid}')
project_uid=$(kubectl -n default get project software-factory -o jsonpath='{.metadata.uid}')
environment_uid=$(kubectl -n default get environment development -o jsonpath='{.metadata.uid}')
workload_namespace=$(kubectl get ns -l "openchoreo.dev/project-uid=$project_uid,openchoreo.dev/environment-uid=$environment_uid" -o json | jq -er 'if (.items | length) == 1 then .items[0].metadata.name else error("Expected one development workload namespace") end')
export component_uid project_uid environment_uid workload_namespace
envsubst '${component_uid} ${project_uid} ${environment_uid} ${workload_namespace}' < "$(dirname "$0")/resources.yaml.in" |
    kubectl apply "$@" -f -
