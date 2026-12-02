"""Per-process Prometheus measurements with bounded route labels."""
import time

from fastapi import Response
from .limits import RequestLimits

from prometheus_client import CollectorRegistry, Counter, Histogram, CONTENT_TYPE_LATEST, generate_latest


def install_metrics(app):
    app.add_middleware(RequestLimits)
    registry = CollectorRegistry()
    requests = Counter('workbench_http_requests_total', 'Completed HTTP requests', ['method', 'route', 'status'], registry=registry)
    latency = Histogram('workbench_http_request_duration_seconds', 'HTTP response latency', ['method', 'route'], registry=registry)
    app.state.business = Counter('workbench_operations_total', 'Successful business operations', ['operation'], registry=registry)

    @app.middleware('http')
    async def measurements(request, call_next):
        # ASGI root_path describes the external prefix. OpenChoreo may strip it
        # before forwarding, while Starlette mounts expect it in scope.path.
        prefix = request.scope.get('root_path', '').rstrip('/')
        path = request.scope['path']
        if prefix and path != prefix and not path.startswith(prefix + '/'):
            request.scope['path'] = prefix + path
            request.scope['raw_path'] = (prefix + path).encode('utf-8')
        started = time.monotonic()
        response = await call_next(request)
        route = getattr(request.scope.get('route'), 'path', 'unmatched')
        requests.labels(request.method, route, str(response.status_code)).inc()
        latency.labels(request.method, route).observe(time.monotonic() - started)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        relative_path = request.scope['path'][len(prefix):] if prefix else request.scope['path']
        if relative_path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.get('/metrics', include_in_schema=False)
    def metrics():
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)
