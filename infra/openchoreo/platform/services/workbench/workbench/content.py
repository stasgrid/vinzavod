"""Read authored developer content from configured read-only directories."""
import json
from pathlib import Path


def guides(directory):
    root = Path(directory).resolve()
    pages = []
    for path in sorted(root.glob('*.md')):
        if not path.resolve().is_relative_to(root):
            continue
        body = path.read_text(encoding='utf-8')
        title = next((line[2:].strip() for line in body.splitlines() if line.startswith('# ')), path.stem)
        pages.append({'slug': path.stem, 'title': title, 'body': body})
    return pages


def templates(directory):
    root = Path(directory).resolve()
    result = []
    if not root.exists():
        return result
    for directory in sorted(root.iterdir()):
        if not directory.is_dir() or directory.name.startswith('.') or not directory.resolve().is_relative_to(root):
            continue
        metadata = {}
        manifest = directory / 'manifest.json'
        if manifest.exists() and manifest.resolve().is_relative_to(root):
            metadata = json.loads(manifest.read_text(encoding='utf-8'))
        files = []
        for path in sorted(directory.rglob('*')):
            relative = path.relative_to(directory)
            if path.is_file() and path.name != 'manifest.json' and not any(part.startswith('.') for part in relative.parts) and path.resolve().is_relative_to(root):
                files.append({'path': relative.as_posix(), 'content': path.read_text(encoding='utf-8')})
        result.append({'name': metadata.get('name', directory.name), 'description': metadata.get('description', ''), 'files': files})
    return result
