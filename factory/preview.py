"""Separate browser origin for each generated application, isolated from control APIs."""
import re
from pathlib import Path
from fastapi import FastAPI,Request,HTTPException
from fastapi.responses import Response
from factory.store import Store

ROOT=Path(__file__).resolve().parents[1]
def create_preview_app(data_dir=None):
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    store=Store(Path(data_dir or ROOT/'data'))
    @app.api_route('/{path:path}',methods=['GET','POST','PUT','PATCH','DELETE','OPTIONS','HEAD'])
    async def proxy(path:str,request:Request):
        host=request.headers.get('host','').split(':')[0]
        match=re.fullmatch(r'([a-f0-9]{12})-(development|staging|production)\.localhost',host)
        if not match:raise HTTPException(404,'Неизвестное приложение')
        id,environment=match.groups()
        try:task=store.get(id)
        except KeyError:raise HTTPException(404,'Неизвестное приложение')
        deployment=next((d for d in task['deployments'] if d['environment']==environment and d['status']=='running'),None)
        if not deployment:raise HTTPException(404,'Среда не развёрнута')
        origin=request.headers.get('origin')
        if request.method not in ('GET','HEAD','OPTIONS') and origin and origin!='http://'+request.headers['host']:
            raise HTTPException(403,'Cross-origin mutation denied')
        data=await request.body()
        if len(data)>1048576:raise HTTPException(413)
        from factory.cluster import proxy_service
        try:
            code,headers,body=proxy_service(deployment['namespace'],task['component'],request.method,'/'+path+('?' + request.url.query if request.url.query else ''),data,dict(request.headers))
            headers.pop('Content-Security-Policy',None)
            headers['Content-Security-Policy']="default-src 'self' 'unsafe-inline' data:; connect-src 'self'; frame-ancestors 'none'"
            return Response(body,status_code=code,headers=headers)
        except Exception as exc:raise HTTPException(502,str(exc))
    return app
app=create_preview_app()
