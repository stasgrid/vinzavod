"""Subprocess CLI: PROMPT_FILE WORKSPACE OUTPUT_FILE; JSON result only on success."""
import json
import os
from pathlib import Path
import sys
import tempfile

from .adapter import generate, GenerationFailure


def main():
    if len(sys.argv) != 4:
        print('usage: python -m agent_runtime PROMPT_FILE WORKSPACE OUTPUT_FILE', file=sys.stderr)
        return 2
    prompt_path, workspace, output = map(Path, sys.argv[1:])
    try:
        if prompt_path.stat().st_size > 16_000:
            raise ValueError('Prompt file too large')
        result = generate(prompt_path.read_text(encoding='utf-8'), workspace,
                          lambda message: print(message, file=sys.stderr, flush=True))
        output.parent.mkdir(parents=True, exist_ok=True)
        # Atomic JSON publication means a killed process never exposes a partial result.
        fd, temporary = tempfile.mkstemp(prefix='.agent-output-', dir=output.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(result, stream)
            os.replace(temporary, output)
        finally:
            if os.path.exists(temporary): os.unlink(temporary)
        return 0
    except Exception as exc:
        # Adapter exceptions are intentionally sanitized. Never print provider tracebacks.
        if isinstance(exc, GenerationFailure):
            print(str(exc), file=sys.stderr)
        else:
            print(f'OpenHands failed: {type(exc).__name__}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
