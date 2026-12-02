"""Exercise native immutable release promotion and rollback on the lightweight starter."""
import json
import time
import urllib.error
import urllib.request

from deploy.apply import ROOT, apply, bind_component, component_url, get, kube, project_limits


def version_at(url, version, environment, timeout=180):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            with opener.open(url + '/version', timeout=5) as response:
                last = json.load(response)
                if last == {'version': version, 'environment': environment}:
                    return last
        except (OSError, urllib.error.URLError, ValueError):
            pass
        time.sleep(2)
    raise RuntimeError(f'Version check failed for {environment}: {last}')


def main():
    runtime = json.loads((ROOT / 'generated/runtime.json').read_text())
    evidence_path = ROOT / 'generated/promotion.json'
    evidence = json.loads(evidence_path.read_text())
    v1 = evidence['v1_release']
    events = []
    namespaces = {env: get('projectreleasebinding', 'developer-hub-' + env)['status']['namespace'] for env in ('development', 'staging', 'production')}
    apply([project_limits(ns, 'developer-hub') for ns in namespaces.values()])

    def promote(environment, release, version, action):
        bind_component('starter-api', environment, release=release, small=True)
        url = component_url('starter-api', namespaces[environment])
        result = version_at(url, version, environment)
        deployments = get('deployments', namespace=namespaces[environment])['items']
        deployment = next(x for x in deployments if x['metadata'].get('labels', {}).get('openchoreo.dev/component') == 'starter-api')
        events.append({'action': action, 'environment': environment, 'release': release, 'url': url,
                       'response': result, 'image': deployment['spec']['template']['spec']['containers'][0]['image']})
        print(action, environment, version, flush=True)

    promote('staging', v1, '1.0.0', 'initial-promotion')
    old_latest = get('component', 'starter-api')['status']['latestRelease']['name']
    workload = get('workload', 'starter-api')
    container = workload['spec']['container']
    container['image'] = runtime['application_image']
    next(env for env in container['env'] if env['key'] == 'APP_VERSION')['value'] = '2.0.0'
    kube('patch', 'workload', 'starter-api', '-n', 'default', '--type=merge', '-p', json.dumps({'spec': {'container': container}}))
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        v2 = get('component', 'starter-api')['status']['latestRelease']['name']
        if v2 != old_latest:
            break
        time.sleep(2)
    else:
        raise RuntimeError('No new immutable release after image/config update')
    promote('development', v2, '2.0.0', 'new-release')
    promote('staging', v2, '2.0.0', 'promotion')
    promote('staging', v1, '1.0.0', 'rollback')
    promote('staging', v2, '2.0.0', 're-promotion')
    promote('production', v2, '2.0.0', 'promotion')
    evidence.update({'v2_release': v2, 'v2_image': runtime['application_image'], 'evidence': events})
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + '\n')
    runtime['starter_version'] = '2.0.0'
    runtime['starter_environments'] = {env: component_url('starter-api', ns) for env, ns in namespaces.items()}
    (ROOT / 'generated/runtime.json').write_text(json.dumps(runtime, indent=2) + '\n')


if __name__ == '__main__':
    main()
