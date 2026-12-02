"""Periodic authenticated local platform check; no third-party dependencies."""
import json
import os
import signal
import threading
import urllib.error
import urllib.parse
import urllib.request

STOP = threading.Event()


def log(event, **fields):
    # Never log exceptions, headers, environment variables or response bodies.
    print(json.dumps({"event": event, **fields}, ensure_ascii=False), flush=True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Do not forward Authorization to a redirect target.
        return None


def configuration():
    url = os.environ.get("WORKBENCH_URL", "").strip().rstrip("/")
    token = os.environ.get("PLATFORM_TOKEN", "")
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or not token or "\n" in token or "\r" in token):
        raise ValueError("Invalid local configuration")
    return url + "/api/overview", token


def check_once(opener):
    try:
        url, token = configuration()
    except (ValueError, TypeError):
        log("configuration_error", hint="Set WORKBENCH_URL and PLATFORM_TOKEN via secret env")
        return
    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
    try:
        with opener.open(request, timeout=10) as response:
            raw = response.read(65537)
            if len(raw) > 65536:
                log("invalid_response", reason="response_too_large")
                return
            data = json.loads(raw)
            if not isinstance(data, dict) or not isinstance(data.get("services"), dict):
                log("invalid_response", reason="unexpected_schema")
                return
            # Only approved numeric fields and bounded service enums are logged.
            counts = {key: value for key in ("documents", "chunks", "runs")
                      if isinstance((value := data.get(key)), int) and not isinstance(value, bool)}
            services = {key: value if value in ("ready", "unavailable") else "unknown"
                        for key in ("database", "ollama", "mlflow")
                        for value in (data["services"].get(key),)}
            log("overview_checked", **counts, services=services)
    except urllib.error.HTTPError as error:
        log("http_error", status=error.code)
    except (urllib.error.URLError, TimeoutError, OSError):
        log("connection_error")
    except (ValueError, UnicodeError, TypeError):
        log("invalid_response", reason="invalid_json")


def main():
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: STOP.set())
    opener = urllib.request.build_opener(NoRedirect())
    log("worker_started", interval_seconds=60)
    while not STOP.is_set():
        check_once(opener)
        # Fixed 60s pause after every result, including auth/config/network errors.
        # Event.wait allows prompt SIGTERM without a busy loop.
        STOP.wait(60)
    log("worker_stopped")


if __name__ == "__main__":
    main()
