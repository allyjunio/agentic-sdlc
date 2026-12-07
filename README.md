# Agentic SDLC prototype: URL shortener

This is a **deterministic, template-based demonstration**, not an LLM-powered software engineer or a production-ready release system. It implements three scenarios and produces reviewable artifacts under an isolated run directory. Humans own approval and deployment decisions.

## Setup

Requires Python 3.10+ and Git (Git is not required for workflow rollback).

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q -p no:cacheprovider
```

## Run and inspect

```bash
# Human approvals are requested for assumptions, architecture and release.
python cli.py --scenario all

# Demo only: simulate approvals and a policy failure followed by rollback/retry.
python cli.py --scenario all --auto-approve --inject-fault

# Serve the checked-in ambiguous-scenario template. Use a securely provided key.
export SHORTENER_API_KEY='<set-a-local-key>'
uvicorn app:app --app-dir workspace
```

Create a link with `POST /api/v1/urls` and JSON `{"url":"https://example.com","ttl_seconds":3600,"custom_alias":"launch"}`. Supply `X-API-Key` when enabled. `GET /{code}` returns a 302 and atomically increments clicks; `GET /api/v1/urls/{code}/analytics` returns the count. API schema and interactive documentation are available at `/openapi.json` and `/docs`.

Use the printed artifact path to serve a scenario's generated `app.py` instead of the template. The SQLite database defaults to `shortener.db` alongside the app; `SHORTENER_DB` overrides it. Each run writes an audit JSON, telemetry database, and artifacts under `audit_logs/` (ignored by Git). Treat these as potentially sensitive; audit records contain requirements, decisions and test output.

## Architecture and scenarios

The explicit graph in `orchestrator/engine.py` controls stage readiness: requirements → clarification → impact → architecture → architecture approval → implementation; QA and documentation fan out; policy waits for documentation; verification joins QA and policy; release approval precedes artifact completion. Each stage has recorded entry and exit events with predecessor IDs. The scheduler only starts nodes whose dependencies passed. Persisted state and lineage are review evidence, not a resumable execution engine.

| Scenario | Decomposition and validation |
|---|---|
| Greenfield | Generate creation, redirect, TTL and click analytics; test API behavior. |
| Brownfield | Analyze the prior workspace's Python functions; add aliases and literal non-public-IP filtering; re-run tests and policy checks. `--scenario all` uses the preceding greenfield output as its baseline. |
| Ambiguous | Propose key authentication, a per-process sliding-window rate limit and structured creation logs; request approval of assumptions, then implement and validate them. |

Implementation is a fixed scenario-specific template, not arbitrary requirement interpretation or a general brownfield patch. The impact scan lists functions, not full data-flow analysis. Replanning is limited to verification failure: it restores the controlled files in the isolated run, records QA and policy feedback, requests architecture approval again, and invalidates and reruns the affected downstream graph. The only built-in fallback is regenerating without the optional injected demo fault. Arbitrary upstream edits, resumption after process crashes, and autonomous code repair are not implemented.

The approval gates use an interactive yes/no prompt, not authenticated identity or separation of duties. `--auto-approve` is explicitly recorded as simulated and must not be used as evidence of human approval. Completion means artifacts passed these prototype checks, not that they were deployed.

## Safety, validation and trade-offs

Runs copy the source workspace to a unique directory. Rollback restores only the three controlled output files within that copy; it does not reset Git, delete unrelated files, or change the source workspace. The policy gate checks actual changed paths and scans for a few dangerous patterns; it is not a complete security, secret, compliance, or malware scanner. Exceptions and rejected gates stop the run and are recorded. There are bounded retries and a test timeout. Telemetry reports success, latency, retries, rollbacks and mean time to recovery for recovered incidents; unrecovered incidents are excluded from MTTR.

SQLite makes records persistent and click updates atomic on one host. The sliding-window limiter is process-local, resets on restart, and is not suitable for multiple workers. The key must be provided externally; missing configuration fails closed. HTTPS, key rotation, authorization for analytics, distributed rate limiting, robust input/domain reputation checks, backups, audit retention, monitoring, and deployment controls are outside this prototype. The service redirects rather than fetching target URLs; literal non-public IP and localhost checks do **not** prevent domains resolving to private addresses or prevent malicious public redirects. No referrers are retained. The demo has no user isolation and should not be exposed as a production service.

The tests cover API requests, TTL, alias collisions, authentication, rate limiting, concurrent clicks, graph dependencies, approval rejection, fault recovery, safe-stop, policy checks and source workspace preservation. Generated scenario tests are re-run as a workflow gate. Review the audit JSON and generated engineering summary for each run; audit records are local files and are not tamper-evident or audit-grade.
