#!/usr/bin/env bash
export SUBSTRATE_HOME=/home/stanislavgrid/software-factory/substrate
export PATH="$SUBSTRATE_HOME/go/bin:$SUBSTRATE_HOME/bin:$PATH"
export KUBECONFIG="$SUBSTRATE_HOME/kubeconfig"
export KIND_CLUSTER_NAME=substrate-demo
export ATE_INSTALL_KIND=true
export GOMAXPROCS=4
export GOFLAGS=-p=4
