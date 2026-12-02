"""Exercise the real admin OAuth authorization-code flow without printing tokens."""
import json
import secrets
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

credentials = json.loads((Path(__file__).parent / 'private/credentials.json').read_text())
issuer = 'http://thunder.openchoreo.localhost:18080'
redirect = 'http://openchoreo.localhost:18080/api/auth/openchoreo-auth/handler/frame'

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)

def request(url, payload=None, form=False, token=None):
    headers = {}
    data = None
    if payload is not None:
        data = (urllib.parse.urlencode(payload) if form else json.dumps(payload)).encode()
        headers['Content-Type'] = 'application/x-www-form-urlencoded' if form else 'application/json'
    if token:
        headers['Authorization'] = 'Bearer ' + token
    try:
        with opener.open(urllib.request.Request(url, data=data, headers=headers), timeout=20) as response:
            body = response.read()
            return response.status, response.headers, json.loads(body) if body else None
    except urllib.error.HTTPError as error:
        if error.code == 302:
            return error.code, error.headers, None
        raise RuntimeError(f'HTTP {error.code} from {urllib.parse.urlparse(url).path}') from None

def authenticate(password):
    state = secrets.token_urlsafe(20)
    params = dict(response_type='code', client_id='openchoreo-backstage-client', redirect_uri=redirect,
                  scope='openid profile email groups', state=state)
    status, headers, _ = request(issuer + '/oauth2/authorize?' + urllib.parse.urlencode(params))
    assert status == 302, 'Authorization did not redirect'
    query = urllib.parse.parse_qs(urllib.parse.urlparse(headers['Location']).query)
    execution = query['executionId'][0]
    _, _, challenge = request(issuer + '/flow/execute', {'executionId': execution})
    _, _, result = request(issuer + '/flow/execute', {
        'executionId': execution, 'challengeToken': challenge['challengeToken'],
        'action': 'action_001', 'inputs': {'username': 'admin@openchoreo.dev', 'password': password},
    })
    return state, query['authId'][0], result

_, _, rejected = authenticate('Admin@123')
assert rejected.get('flowStatus') != 'COMPLETE' and not rejected.get('assertion'), 'Default password remains valid'
assert rejected.get('data', {}).get('error') or rejected.get('error'), 'Default password rejection lacked an authentication error'
print('PASS: default administrator password rejected')
state, auth_id, accepted = authenticate(credentials['admin@openchoreo.dev'])
assert accepted.get('flowStatus') == 'COMPLETE' and accepted.get('assertion'), 'Private administrator login failed'
print('PASS: private administrator password accepted')
_, _, callback = request(issuer + '/oauth2/auth/callback', {'authId': auth_id, 'assertion': accepted['assertion']})
callback_query = urllib.parse.parse_qs(urllib.parse.urlparse(callback['redirect_uri']).query)
assert callback_query['state'][0] == state, 'OAuth state mismatch'
_, _, tokens = request(issuer + '/oauth2/token', {
    'grant_type': 'authorization_code', 'client_id': 'openchoreo-backstage-client',
    'client_secret': credentials['backstage-portal-secret'], 'code': callback_query['code'][0],
    'redirect_uri': redirect,
}, form=True)
assert tokens.get('access_token'), 'OAuth did not return an access token'
status, _, namespaces = request('http://api.openchoreo.localhost:18080/api/v1/namespaces', token=tokens['access_token'])
assert status == 200, 'Authenticated API access failed'
print('PASS: OAuth authorization-code exchange and authenticated OpenChoreo API request')
