"""One PDF subprocess at a time; the API process never imports a PDF parser."""
import os
import subprocess
import sys
import threading

from fastapi import HTTPException

_EXTRACTING = threading.BoundedSemaphore(1)


def extract_pdf(data):
    if not _EXTRACTING.acquire(blocking=False):
        raise HTTPException(503, 'PDF extraction is busy; retry shortly')
    try:
        environment = {key: os.environ[key] for key in ('PATH', 'PYTHONPATH') if key in os.environ}
        environment['PYTHONDONTWRITEBYTECODE'] = '1'
        result = subprocess.run([sys.executable, '-m', 'workbench.pdf_worker'], input=data,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=environment, timeout=6, check=True)
        # Child output is capped by its 160000-character budget. Validate bytes
        # before decoding as a final boundary check; no unbounded parser data enters API memory.
        if len(result.stdout) > 4 * 160_000:
            raise ValueError('Oversize extraction output')
        return result.stdout.decode('utf-8')
    except (subprocess.SubprocessError, UnicodeError, ValueError, OSError):
        raise HTTPException(422, 'PDF is invalid, empty, encrypted or exceeds its extraction resource budget') from None
    finally:
        _EXTRACTING.release()
