# Standalone demo and runtime modes

## Windows setup without Docker

Use a complete Python environment already present at `D:\OpsPilot\.venv` or `D:\OpsPilot\backend\.venv`. The startup scripts check for FastAPI, LangGraph and Uvicorn before running. To recreate a missing environment safely on D, run these explicit commands only when needed:

```powershell
cd D:\OpsPilot
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
cd frontend
npm.cmd ci --cache D:\OpsPilot\tmp\npm-cache --no-audit --no-fund
```

The Python and npm environments occupy space on D. The scripts never install Docker or download browser binaries. Start both processes with `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Start-Demo.ps1` from the repository root. For separate terminals, run `scripts\Start-Backend.ps1 -Mode demo` and `scripts\Start-Frontend.ps1 -DataMode backend-demo`. Use `scripts\Test-Local.ps1` for available backend tests and frontend type checking, linting, component tests and build. Browser tests use an installed Edge channel: run `npm.cmd run test:e2e:backend` while the standalone demo is running; run `npm.cmd run test:e2e` with the browser-only fixture server.

## Pipeline and API

`POST /api/v1/demo/scenarios/{key}/inject` accepts a caller-selected `idempotency_key`, `omit_traces` and `provider_outage`. The eight keys are listed by `GET /api/v1/demo/scenarios`. Injection writes correlated log, metric, trace and anomaly observations, then creates an incident. Reusing the same key and scenario returns the same incident; reusing the key for a different scenario returns a conflict. The request correlation ID is recorded in incident history and response headers.

The existing frontend API client then calls the normal `/api/v1/services`, `/incidents`, `/telemetry`, `/incidents/{id}/investigations`, `/rca`, `/remediation/plans`, `/knowledge-base` and `/report` routes. The demo router implements these contracts only when `APP_ENV=demo`. A deterministic mock investigation assembles real structured `Evidence` and `RCAReport` models from synthetic observations. Seeded runbooks are indexed into Phase 06's in-memory store and retrieved through its hybrid search pipeline using a local token-hash embedding provider; no external model is called. The resulting evidence passes through the Phase 08 `rank_investigation` engine. It marks claims provisional rather than confirmed. The Phase 08 `RemediationCoordinator`, in-memory plan repository and allowlisted simulated action provider enforce separate proposal, approval and execution roles, plan hashes and recovery checks.

`provider_outage=true` yields an inconclusive investigation with retained telemetry evidence and blocks remediation proposals. `omit_traces=true` leaves the trace source missing and records that gap. Rejected plans cannot execute. A backend restart resets all in-memory state; no resume is claimed.

## Runtime separation

The application factory installs only the demo router in `APP_ENV=demo` and skips PostgreSQL/Redis startup. The normal routers and production adapters remain selected for development, test, staging and production. Development starts without Docker only if its configured infrastructure is reachable; unavailable integrations return errors rather than switching to demo state. Production startup validates required integration settings before creating clients, and the existing production remediation provider fails closed until an authorized infrastructure adapter is configured. No external OpenAI call occurs in demo mode.

The demo login is deliberately fictional: any nonempty password is accepted, and the requested preview role selects a stable demo identity. Do not expose demo mode to untrusted networks. Startup scripts bind to `127.0.0.1`. The frontend labels this mode and never uses browser fixtures when `VITE_DATA_MODE=backend-demo`.

## Verification boundaries

The no-Docker integration suite exercises all eight scenario definitions, correlated events, provider outage, partial evidence, idempotency, a separate human approval, execution, recovery, report creation and process restart. It does not validate PostgreSQL persistence, Redis delivery, live Qdrant retrieval, external telemetry, OpenAI availability or real infrastructure remediation. Those integrations require their own connected environment and remain deferred.
