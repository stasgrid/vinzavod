#!/bin/sh
# Area 1: Traits (ClusterTraits) on showcase components + low-risk existing ones.
# Traits are part of Component.spec.traits; per-environment knobs go to ReleaseBinding.spec.traitEnvironmentConfigs.
set -e
K="docker exec -i k3d-openchoreo-server-0 kubectl"
p() { $K patch component "$1" --type merge -p "$2"; }

# snip-api: autoscaling 1..3 @60% CPU, readiness+liveness on /health (pings Postgres), 2 alert rules
p snip-api '{"spec":{"traits":[
 {"kind":"ClusterTrait","name":"horizontal-pod-autoscaler","instanceName":"autoscale","parameters":{"replicas":{"min":1,"max":3},"targetUtilization":{"cpu":60}}},
 {"kind":"ClusterTrait","name":"health-probes","instanceName":"health","parameters":{
   "readiness":{"enabled":true,"handler":{"httpGet":{"path":"/health","port":8080}},"periodSeconds":10,"timeoutSeconds":2},
   "liveness":{"enabled":true,"handler":{"httpGet":{"path":"/health","port":8080}},"initialDelaySeconds":10,"periodSeconds":20,"timeoutSeconds":2}}},
 {"kind":"ClusterTrait","name":"observability-alert-rule","instanceName":"api-errors","parameters":{
   "description":"Snip API: больше 5 ошибок в логах за 5 минут","severity":"critical",
   "source":{"type":"log","query":"error"},"condition":{"window":"5m","interval":"1m","operator":"gt","threshold":5}}},
 {"kind":"ClusterTrait","name":"observability-alert-rule","instanceName":"api-cpu","parameters":{
   "description":"Snip API: CPU выше 80% от запроса","severity":"warning",
   "source":{"type":"metric","metric":"cpu_usage"},"condition":{"window":"5m","interval":"1m","operator":"gt","threshold":80}}}
]}}'

# snip-analytics: probes + persistent volume for its local export/cache dir + memory alert
p snip-analytics '{"spec":{"traits":[
 {"kind":"ClusterTrait","name":"health-probes","instanceName":"health","parameters":{
   "readiness":{"enabled":true,"handler":{"httpGet":{"path":"/health","port":8081}},"periodSeconds":10,"timeoutSeconds":2},
   "liveness":{"enabled":true,"handler":{"httpGet":{"path":"/health","port":8081}},"initialDelaySeconds":10,"periodSeconds":20,"timeoutSeconds":2}}},
 {"kind":"ClusterTrait","name":"persistent-volume-claim","instanceName":"reports","parameters":{"mountPath":"/var/lib/snip-reports","accessMode":"ReadWriteOnce"}},
 {"kind":"ClusterTrait","name":"observability-alert-rule","instanceName":"analytics-memory","parameters":{
   "description":"Snip Analytics: память выше 85% от запроса","severity":"warning",
   "source":{"type":"metric","metric":"memory_usage"},"condition":{"window":"5m","interval":"1m","operator":"gt","threshold":85}}}
]}}'

# snip-web: autoscaling 1..3, readiness on /, 404 burst alert (log-based, low threshold so traffic can trip it)
p snip-web '{"spec":{"traits":[
 {"kind":"ClusterTrait","name":"horizontal-pod-autoscaler","instanceName":"autoscale","parameters":{"replicas":{"min":1,"max":3},"targetUtilization":{"cpu":60}}},
 {"kind":"ClusterTrait","name":"health-probes","instanceName":"health","parameters":{
   "readiness":{"enabled":true,"handler":{"httpGet":{"path":"/","port":3000}},"periodSeconds":10},
   "liveness":{"enabled":true,"handler":{"tcpSocket":{"port":3000}},"initialDelaySeconds":5,"periodSeconds":20}}},
 {"kind":"ClusterTrait","name":"observability-alert-rule","instanceName":"web-404-burst","parameters":{
   "description":"Snip Web: всплеск запросов к несуществующим коротким ссылкам (404)","severity":"info",
   "source":{"type":"log","query":"404"},"condition":{"window":"5m","interval":"1m","operator":"gt","threshold":3}}},
 {"kind":"ClusterTrait","name":"observability-alert-rule","instanceName":"traffic-heartbeat","parameters":{
   "description":"Snip Web: живой трафик — больше 5 созданий ссылок за 5 минут (info, демонстрирует доставку алертов)","severity":"info",
   "source":{"type":"log","query":"shorten"},"condition":{"window":"5m","interval":"1m","operator":"gt","threshold":5}}}
]}}'

# greeter: probes + HPA (promotion reference component)
p greeter '{"spec":{"traits":[
 {"kind":"ClusterTrait","name":"horizontal-pod-autoscaler","instanceName":"autoscale","parameters":{"replicas":{"min":1,"max":3},"targetUtilization":{"cpu":70}}},
 {"kind":"ClusterTrait","name":"health-probes","instanceName":"health","parameters":{
   "readiness":{"enabled":true,"handler":{"httpGet":{"path":"/greeter/greet","port":9090}},"periodSeconds":10},
   "liveness":{"enabled":true,"handler":{"tcpSocket":{"port":9090}},"initialDelaySeconds":5,"periodSeconds":20}}}
]}}'
echo "traits applied"
