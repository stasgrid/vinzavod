"""MLflow 3.18 supported authorization_function: signed edge identity or Basic service auth.

The edge assertion is a short-lived credential. Never accept this header from a
public caller; the deployed edge strips it and injects the session auth result.
"""
from functools import lru_cache
import hashlib
import os
import secrets

from flask import g, request, request_tearing_down, Response
import jwt
from mlflow.exceptions import MlflowException
from werkzeug.datastructures import Authorization
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool


@lru_cache(maxsize=1)
def _lock_engine(uri):
    # Separate non-pooled connections prevent requests waiting on a subject lock
    # from exhausting MLflow's own metadata/auth connection pool.
    return create_engine(uri, poolclass=NullPool)


def _release_identity_lock(sender, **kwargs):
    connection = g.pop('forge_identity_connection', None)
    if connection is not None:
        connection.close()  # rolls back the advisory-lock transaction


request_tearing_down.connect(_release_identity_lock, weak=False)


def _lock_identity(store, subject):
    connection = _lock_engine(store.db_uri).connect()
    g.forge_identity_connection = connection
    if connection.dialect.name != 'postgresql':
        raise RuntimeError('The identity bridge requires PostgreSQL auth persistence')
    connection.execute(text("SET LOCAL lock_timeout = '5s'"))
    identifier = int.from_bytes(hashlib.sha256(subject.encode()).digest()[:8], signed=True)
    connection.execute(text('SELECT pg_advisory_xact_lock(:identifier)'), {'identifier': identifier})


def _sync_identity(store, subject, role):
    from mlflow.server.handlers import _get_tracking_store
    from mlflow.utils.workspace_utils import DEFAULT_WORKSPACE_NAME

    # Native FastAPI authorization outlives the hook's temporary Flask context.
    # Distinct immutable role principals prevent another valid assertion for
    # this subject from changing the permissions that request will resolve.
    username = 'forge-' + hashlib.sha256(subject.encode()).hexdigest() + '-' + role
    if not store.has_user(username):
        try:
            store.create_user(username, secrets.token_urlsafe(48), is_admin=False)
        except MlflowException as error:
            if error.error_code != 'RESOURCE_ALREADY_EXISTS':
                raise
    # Reapply this account's immutable role policy to repair manual changes.
    # A role change selects another account; it never elevates this account.
    user = store.update_user(username, is_admin=role == 'admin')
    name = 'identity-' + username
    try:
        managed = store.get_role_by_name(DEFAULT_WORKSPACE_NAME, name)
    except MlflowException as error:
        if error.error_code != 'RESOURCE_DOES_NOT_EXIST':
            raise
        try:
            managed = store.create_role(name=name, workspace=DEFAULT_WORKSPACE_NAME)
        except MlflowException as error:
            if error.error_code != 'RESOURCE_ALREADY_EXISTS':
                raise
            managed = store.get_role_by_name(DEFAULT_WORKSPACE_NAME, name)
    # Discard ownership/manual grants outside this role policy. Leave shared
    # role definitions untouched; only detach this identity's assignments.
    roles = store.list_user_roles(user.id)
    for old in roles:
        if old.id != managed.id:
            store.unassign_role_from_user(user.id, old.id)
    if all(old.id != managed.id for old in roles):
        try:
            store.assign_role_to_user(user.id, managed.id)
        except MlflowException as error:
            if error.error_code != 'RESOURCE_ALREADY_EXISTS':
                raise
    permission = 'READ' if role == 'viewer' else 'MANAGE'
    desired = {('registered_model', 'iris-classifier'): permission}
    experiment = _get_tracking_store().get_experiment_by_name('platform-iris')
    if experiment is not None:
        desired[('experiment', experiment.experiment_id)] = permission
    existing = store.list_role_permissions(managed.id)
    for item in existing:
        resource = (item.resource_type, item.resource_pattern)
        if resource not in desired:
            store.remove_role_permission(item.id)
        elif item.permission != desired[resource]:
            store.update_role_permission(item.id, desired[resource])
    for (resource_type, resource_pattern), value in desired.items():
        if not any((item.resource_type, item.resource_pattern) == (resource_type, resource_pattern) for item in existing):
            store.add_role_permission(managed.id, resource_type, resource_pattern, value)
    return Authorization('forge', {'username': username})


def authenticate_request():
    """Return the documented Werkzeug Authorization / Flask Response interface."""
    from mlflow.server.auth import authenticate_request_basic_auth, store

    if 'forge_authorization' in g:
        return g.forge_authorization
    assertion = request.headers.get('X-Forge-Identity')
    if assertion is None:
        # Identity-managed users can never acquire a second, non-expiring login
        # through MLflow's password-changing API. Existing service users retain Basic.
        if request.authorization and (request.authorization.username or '').startswith('forge-'):
            return Response('Account sign-in required', status=401)
        return authenticate_request_basic_auth()
    key = os.environ.get('MLFLOW_IDENTITY_KEY', '')
    try:
        if len(key) < 32:
            raise jwt.InvalidTokenError('Missing signing configuration')
        claims = jwt.decode(assertion, key, algorithms=['HS256'], issuer='ai-forge-edge', audience='mlflow',
                            options={'require': ['iss', 'aud', 'sub', 'role', 'iat', 'exp']})
        if (not claims['sub'] or claims['exp'] - claims['iat'] > 60 or claims['exp'] <= claims['iat']):
            raise jwt.InvalidTokenError('Invalid assertion lifetime')
    except (jwt.PyJWTError, TypeError, ValueError):
        return Response('Invalid edge identity', status=401)
    if claims['role'] not in ('admin', 'editor', 'viewer'):
        return Response('Invalid identity role', status=403)
    # Serialize provisioning and grant repair across processes. Native FastAPI
    # releases its temporary Flask context before authorization; role-qualified
    # accounts, rather than this lock's lifetime, isolate native permissions.
    try:
        _lock_identity(store, claims['sub'])
        result = _sync_identity(store, claims['sub'], claims['role'])
    except Exception:
        return Response('Identity permissions are unavailable', status=503)
    # MLflow permits resource creation without an existing-resource grant when
    # workspaces are disabled. Team roles are confined to the seeded resources.
    if claims['role'] != 'admin' and request.path.endswith(('/mlflow/experiments/create', '/mlflow/registered-models/create')):
        return Response('Only administrators may create resources', status=403)
    g.forge_authorization = result
    return result
