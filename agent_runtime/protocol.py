"""Pure JSON-generation schema and trusted packaging; no SDK imports."""
OPENAI_MODEL = 'gpt-6-sol'

BUNDLE_SCHEMA = {
    'type': 'object', 'additionalProperties': False, 'required': ['files'],
    'properties': {'files': {'type': 'object', 'additionalProperties': False,
        'required': ['app.py'], 'properties': {
            'app.py': {'type': 'string', 'maxLength': 60000},
            'index.html': {'type': 'string', 'maxLength': 30000}}}}}


def managed_dockerfile(include_html: bool = False) -> str:
    return ('FROM python:3.12-alpine\nWORKDIR /app\nCOPY app.py /app/app.py\n'
            + ('COPY index.html /app/index.html\n' if include_html else '')
            + 'EXPOSE 8080\nCMD ["python", "app.py"]\n')
