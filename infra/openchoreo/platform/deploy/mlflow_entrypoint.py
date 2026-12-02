"""Start authenticated MLflow using private environment values, never CLI secrets in manifests."""
import configparser
import os
from pathlib import Path


def main():
    required = ('MLFLOW_BACKEND_STORE_URI', 'MLFLOW_AUTH_DATABASE_URI', 'MLFLOW_ADMIN_USERNAME', 'MLFLOW_ADMIN_PASSWORD', 'MLFLOW_FLASK_SERVER_SECRET_KEY')
    for name in required:
        if not os.environ.get(name):
            raise SystemExit(f'Missing required setting: {name}')
    auth = configparser.ConfigParser(interpolation=None)
    auth['mlflow'] = {
        'default_permission': 'NO_PERMISSIONS',
        'database_uri': os.environ['MLFLOW_AUTH_DATABASE_URI'],
        'admin_username': os.environ['MLFLOW_ADMIN_USERNAME'],
        'admin_password': os.environ['MLFLOW_ADMIN_PASSWORD'],
        'authorization_function': ('workbench.mlflow_identity:authenticate_request' if os.environ.get('MLFLOW_IDENTITY_KEY')
                                   else 'mlflow.server.auth:authenticate_request_basic_auth'),
    }
    config_path = Path('/tmp/mlflow-auth.ini')
    config_path.touch(mode=0o600)
    with config_path.open('w') as file:
        auth.write(file)
    config_path.chmod(0o600)
    os.environ['MLFLOW_AUTH_CONFIG_PATH'] = str(config_path)
    os.environ['MLFLOW_SERVER_ENABLE_JOB_EXECUTION'] = 'false'
    os.environ['MLFLOW_SERVER_JOB_ENABLE_PERIODIC_TASKS'] = 'false'
    os.environ['MLFLOW_ENABLE_REMOTE_ASSISTANT'] = 'false'
    os.environ['MLFLOW_ENABLE_ASSISTANT_SANDBOX'] = 'true'
    args = ['mlflow', 'server', '--app-name', 'basic-auth', '--host', '0.0.0.0', '--port', '5000', '--workers', '1',
            '--backend-store-uri', os.environ['MLFLOW_BACKEND_STORE_URI'], '--artifacts-destination', '/mlartifacts',
            '--allowed-hosts', 'mlflow.platform.localhost:18443,*.openchoreoapis.localhost:19080,mlflow:5000,mlflow.*:5000,localhost:5000,127.0.0.1:5000']
    os.execvp(args[0], args)


if __name__ == '__main__':
    main()
