"""Small authenticated retrieval quality gate, usable as a scheduled task."""
import json
import os
import urllib.error
import urllib.request


def main():
    base = os.environ['WORKBENCH_URL'].rstrip('/')
    token = os.environ['PLATFORM_TOKEN']
    body = json.dumps({'question': 'Как разблокировать OpenBao после перезагрузки?', 'top_k': 3}).encode()
    request = urllib.request.Request(base + '/api/search', data=body,
        headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=120) as response:
            sources = json.load(response)['sources']
        passed = any('openbao' in (source['title'] + ' ' + source['excerpt']).lower() for source in sources)
        print(json.dumps({'check': 'openbao-retrieval', 'passed': passed, 'retrieved': len(sources)}), flush=True)
        return 0 if passed else 1
    except (OSError, ValueError, KeyError, urllib.error.URLError):
        print(json.dumps({'check': 'openbao-retrieval', 'passed': False, 'error': 'Authenticated retrieval unavailable'}), flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
