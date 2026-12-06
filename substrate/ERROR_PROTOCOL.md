# Validation errors

validate.py writes success evidence only to stdout and exits zero.
On failure it exits 1, leaves stdout empty, and writes one JSON document to stderr:

```json
{"ok":false,"error":{"category":"application","code":"health_timeout","stage":"execute","exception":"HTTPError","actor":"check-..."}}
```

Classification for the adapter:

| category | code | Meaning |
|---|---|---|
| application | health_timeout | Uploaded app did not answer HTTP 200 at /health within its deadline; eligible for app repair |
| application | app_exited | Uploaded app exited before /health passed; eligible for app repair |
| runtime | actor_resume_failed | Router could not resume the actor; do not treat as generated-source bug |
| runtime | create_timeout | Lifecycle create timed out; do not treat as generated-source bug |
| runtime | actor_http_error | Other actor/router HTTP failure |
| runtime | bridge_failed | Other bridge/infrastructure error |
| validation | invalid_payload | Input protocol rejected before actor creation |

Other subprocess timeouts use the stage plus `_timeout`. Detailed response
bodies remain in local attempt logs, not stderr. The bridge does not retry or
fabricate success. The adapter should parse stderr as JSON when available and
preserve nonzero exit as failure.

Each invocation updates logs/last-actor-error.json with actor, timestamp, stage,
status and optional error details. Successful calls replace an old failure with
status=success. Per-actor logs/attempt-check-*.json retain earlier attempts.
This file is diagnostic state, separate from portal status.json.

logs/broken-app-payload.json retains the self.end() application bug as a
negative fixture. logs/broken-app-negative.json proves application/health_timeout,
nonzero exit and empty stdout. No fixture source executes on the host.
