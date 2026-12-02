#!/bin/sh
# Quick status of the showcase: component ReleaseBindings per env + resource bindings
K="docker exec -i k3d-openchoreo-server-0 kubectl"
$K get releasebinding -o jsonpath='{range .items[?(@.spec.owner.projectName=="ai-pdlc-showcase")]}{.metadata.name}{"\t"}{.spec.releaseName}{"\t"}{.status.conditions[?(@.type=="Ready")].status}{"\n"}{end}'
$K get resourcereleasebinding -o jsonpath='{range .items[?(@.spec.owner.projectName=="ai-pdlc-showcase")]}{.metadata.name}{"\t"}{.spec.resourceRelease}{"\t"}{.status.conditions[?(@.type=="Ready")].status}{"\n"}{end}'
