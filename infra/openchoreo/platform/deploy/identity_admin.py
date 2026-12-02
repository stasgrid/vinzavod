"""Provision a canary shared SSO flow and client, preserving original authz and rollback."""
import argparse
import base64
import copy
import json
import os
from pathlib import Path
import secrets
import urllib.error
import urllib.parse
import urllib.request

from deploy.apply import PRIVATE
from deploy.internal import HOSTS, PUBLIC_PORT

DEFAULT_FLOW = '01900000-0000-7000-8000-000000000061'
REFERENCE_FLOW = '01900000-0000-7000-8000-000000000068'
BACKSTAGE_APP = '01900000-0000-7000-8001-000000000060'
PROFILE = PRIVATE / 'internal-production.json'
ADMIN_ENDPOINT = 'http://thunder.openchoreo.localhost:18080'


def load_profile():
    if PROFILE.exists(): return json.loads(PROFILE.read_text())
    os.umask(0o077)
    data = {key: secrets.token_urlsafe(36) for key in ('OIDC_CLIENT_SECRET', 'EDGE_AUTH_TOKEN', 'MLFLOW_IDENTITY_KEY', 'WORKER_READ_TOKEN')}
    data['SESSION_ENCRYPTION_KEY'] = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    data.update({'PUBLIC_URL': f'https://{HOSTS["forge"]}:{PUBLIC_PORT}',
                 'OIDC_ISSUER': f'https://{HOSTS["identity"]}:{PUBLIC_PORT}',
                 'OIDC_CLIENT_ID': 'ai-forge-portal', 'SESSION_COOKIE_DOMAIN': 'platform.localhost',
                 'OIDC_ADMIN_GROUPS': ['admins'], 'OIDC_EDITOR_GROUPS': ['developers', 'platform-engineers'],
                 'OIDC_VIEWER_GROUPS': ['sres']})
    save_profile(data)
    return data


def save_profile(data):
    os.umask(0o077)
    temporary = PROFILE.with_suffix('.new')
    temporary.write_text(json.dumps(data, indent=2)+'\n'); temporary.chmod(0o600); temporary.replace(PROFILE)


class ThunderAdmin:
    def __init__(self, endpoint=ADMIN_ENDPOINT, credentials=None):
        self.endpoint = endpoint.rstrip('/')
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        credentials = credentials or json.loads((PRIVATE/'credentials.json').read_text())
        body = urllib.parse.urlencode({'grant_type':'client_credentials','client_id':'openchoreo-system-app',
            'client_secret':credentials['openchoreo-system-app-secret'],'scope':'system','resource':ADMIN_ENDPOINT+'/mcp'}).encode()
        request = urllib.request.Request(self.endpoint+'/oauth2/token', data=body, headers={'Content-Type':'application/x-www-form-urlencoded'})
        try:
            with self.opener.open(request, timeout=20) as response:self.token=json.load(response)['access_token']
        except (urllib.error.HTTPError,KeyError):raise RuntimeError('Thunder administrator authentication failed') from None

    def request(self, method, path, data=None):
        headers={'Authorization':'Bearer '+self.token}
        body=None
        if data is not None:headers['Content-Type']='application/json';body=json.dumps(data).encode()
        try:
            with self.opener.open(urllib.request.Request(self.endpoint+path, data=body, headers=headers, method=method), timeout=25) as response:
                raw=response.read();return json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            raise RuntimeError(f'Thunder {method} {path.split("?")[0]} returned HTTP {error.code}') from None


def prepare_canary(admin, profile):
    original=admin.request('GET','/flows/'+DEFAULT_FLOW)
    reference=admin.request('GET','/flows/'+REFERENCE_FLOW)
    backstage=admin.request('GET','/applications/'+BACKSTAGE_APP)
    rollback=Path((PRIVATE/'production-rollback-latest.txt').read_text().strip())
    for name,value in [('default-flow',original),('reference-flow',reference),('backstage-application',backstage)]:
        target=rollback/(name+'.json')
        if not target.exists():target.write_text(json.dumps(value,indent=2)+'\n');target.chmod(0o600)
    if not profile.get('shared_flow_id'):
        nodes=copy.deepcopy(original['nodes'])
        start=next(n for n in nodes if n['type']=='START')
        prompt=start['onSuccess']
        credentials=next(n for n in nodes if n.get('executor',{}).get('name')=='CredentialsAuthExecutor')
        authorization=credentials['onSuccess']
        assert next(n for n in nodes if n['id']==authorization)['executor']['name']=='AuthorizationExecutor'
        check=copy.deepcopy(next(n for n in reference['nodes'] if n.get('executor',{}).get('name')=='SSOCheckExecutor'))
        session=copy.deepcopy(next(n for n in reference['nodes'] if n.get('executor',{}).get('name')=='SessionExecutor'))
        check.update({'id':'forge_sso_check','onSuccess':'forge_session','onFailure':prompt})
        check.setdefault('properties',{})['checkpointRef']='forge_session'
        session.update({'id':'forge_session','onSuccess':authorization})
        start['onSuccess']='forge_sso_check';credentials['onSuccess']='forge_session'
        nodes += [check,session]
        created=admin.request('POST','/flows',{'name':'Internal Platform Shared Sign-In','handle':'internal-platform-sso','flowType':'AUTHENTICATION','nodes':nodes})
        profile['shared_flow_id']=created['id'];save_profile(profile)
    if not profile.get('forge_application_id'):
        application={k:copy.deepcopy(backstage[k]) for k in ('ouId','type','allowedUserTypes','assertion') if k in backstage}
        oauth=copy.deepcopy(next(x['config'] for x in backstage['inboundAuthConfig'] if x['type']=='oauth2'))
        oauth.update({'clientId':profile['OIDC_CLIENT_ID'],'clientSecret':profile['OIDC_CLIENT_SECRET'],
            'redirectUris':[profile['PUBLIC_URL']+'/auth/callback'],'postLogoutRedirectUris':[profile['PUBLIC_URL']+'/'],
            'grantTypes':['authorization_code','refresh_token'],'responseTypes':['code'], 'pkceRequired':True,'publicClient':False,'tokenEndpointAuthMethod':'client_secret_post'})
        token=oauth.setdefault('token',{})
        token.setdefault('accessToken',{}).setdefault('userConfig',{}).update({'validityPeriod':900,'attributes':['username','email','given_name','family_name','groups']})
        token.setdefault('idToken',{}).update({'validityPeriod':900,'userAttributes':['username','email','given_name','family_name','groups']})
        application.update({'name':'AI Forge Internal Portal','description':'Internal platform account sign-in; explicit group roles',
                            'authFlowId':profile['shared_flow_id'],'inboundAuthConfig':[{'type':'oauth2','config':oauth}]})
        created=admin.request('POST','/applications',application)
        profile['forge_application_id']=created['id'];save_profile(profile)
    print('Shared-flow canary and dedicated Forge client ready; native Backstage association unchanged.')


def migrate_backstage(admin, profile):
    application=admin.request('GET','/applications/'+BACKSTAGE_APP)
    updated={k:copy.deepcopy(application[k]) for k in ('name','description','ouId','type','authFlowId','allowedUserTypes','assertion','inboundAuthConfig','logoUrl') if k in application}
    updated['authFlowId']=profile['shared_flow_id']
    oauth=next(x['config'] for x in updated['inboundAuthConfig'] if x['type']=='oauth2')
    callback=f'https://{HOSTS["console"]}:{PUBLIC_PORT}/api/auth/openchoreo-auth/handler/frame'
    oauth['clientSecret']=json.loads((PRIVATE/'credentials.json').read_text())['backstage-portal-secret']
    oauth['redirectUris']=list(dict.fromkeys(oauth.get('redirectUris',[])+[callback]))
    oauth['token']['accessToken']['userConfig']['validityPeriod']=900
    oauth['token']['idToken']['validityPeriod']=900
    admin.request('PUT','/applications/'+BACKSTAGE_APP,updated)
    profile['backstage_migrated']=True;save_profile(profile)
    print('Backstage migrated to shared SSO flow; original application retained in private rollback snapshot.')


def integrate_logout(admin,profile):
    application=admin.request('GET','/applications/'+profile['forge_application_id'])
    updated={k:copy.deepcopy(application[k]) for k in ('name','description','ouId','type','authFlowId','allowedUserTypes','assertion','inboundAuthConfig','logoUrl') if k in application}
    oauth=next(x['config'] for x in updated['inboundAuthConfig'] if x['type']=='oauth2')
    oauth['clientSecret']=profile['OIDC_CLIENT_SECRET']
    relay=f'https://{HOSTS["console"]}:{PUBLIC_PORT}/auth/platform-logout'
    oauth['postLogoutRedirectUris']=list(dict.fromkeys(oauth.get('postLogoutRedirectUris',[])+[profile['PUBLIC_URL']+'/',relay]))
    admin.request('PUT','/applications/'+profile['forge_application_id'],updated)
    profile['native_logout_integrated']=True;save_profile(profile)
    print('Forge logout relay registered; client secret and original redirect retained.')


def main():
    parser=argparse.ArgumentParser();parser.add_argument('phase',choices=['canary','migrate-backstage','integrate-logout']);args=parser.parse_args()
    os.umask(0o077);profile=load_profile();admin=ThunderAdmin()
    {'canary':prepare_canary,'migrate-backstage':migrate_backstage,'integrate-logout':integrate_logout}[args.phase](admin,profile)


if __name__=='__main__':main()
