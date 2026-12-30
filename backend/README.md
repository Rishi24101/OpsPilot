# OpsPilot Backend

FastAPI modular monolith backend for OpsPilot (Python 3.11+, SQLAlchemy 2.x async with `asyncpg`, PostgreSQL 16, and Alembic migrations).

## Standalone no-Docker demo (Phase 10)

`APP_ENV=demo` selects a separate process-local API adapter with eight correlated failure scenarios and the Phase 08 RCA/remediation engines. It starts without PostgreSQL, Redis, Qdrant, Celery or OpenAI. Use `..\scripts\Start-Demo.ps1` from the repository root to start both API and frontend, or `..\scripts\Start-Backend.ps1 -Mode demo` for just the API. The normal development and production routers remain selected in other environments, with no automatic mock fallback. See [standalone demo guide](../docs/standalone-demo.md) for contracts and limitations.

## Operational knowledge (Phase 06)

Authenticated knowledge endpoints accept Markdown, TXT, JSON, YAML and PDF files up to 5 MiB. `POST /api/v1/knowledge-base/documents` keeps the JSON Markdown contract; `POST /api/v1/knowledge-base/documents/upload` accepts raw file bytes and metadata query parameters. `GET /documents`, `GET /documents/{id}`, `GET /documents/{id}/status`, `DELETE /documents/{id}`, and `POST /documents/{id}/reindex` manage the versioned catalog. `POST /search` combines dense Qdrant and BM25 keyword results. `POST /incidents/{id}/search` builds a query from the authenticated tenant's incident and returns relevant knowledge plus resolved historical incidents. Paths in this paragraph are relative to `/api/v1/knowledge-base`. ADMIN and SRE_LEAD can write; existing knowledge-read roles can search and list.

PostgreSQL stores redacted document content and version/index status. Qdrant stores redacted chunks and vectors. Production requires both; test fixtures inject in-memory adapters. See [RAG architecture](../docs/architecture/rag-architecture.md) for contracts, filters and limits. PostgreSQL and remote Qdrant have not been tested live without infrastructure.

Set `OPENAI_API_KEY`, `QDRANT_URL`, and optionally `QDRANT_API_KEY` in the environment. The collection uses 1536-dimensional `text-embedding-3-small` vectors. Existing collections with different dimensions or distance fail closed. No sample data or mock service is selected by production wiring.

For a reviewed repository document, run `python -m app.services.ingest_knowledge ../docs/knowledge/orders-database-runbook.md --organization-id <uuid> --document-id order-pool --doc-type runbook --service order --title "Order pool recovery"` from `backend`, replacing the tenant placeholder. The command reads only the file you name. Re-indexing replaces prior chunks for that tenant and document ID. Documents must be reviewed before ingestion; the redactor masks common secrets and identifiers, but cannot guarantee removal of every sensitive detail.

Network-free tests inject the in-memory store and a deterministic embedding fixture. Live PostgreSQL, Redis, Qdrant server, and OpenAI integration remain unverified while infrastructure is unavailable.

## Incident investigations (Phase 07)

`POST /api/v1/incidents/{incident_id}/investigations` queues one active run per incident through Celery. `GET` on the same path lists runs; `GET /{run_id}` returns durable status, structured RCA, usage and activity; `GET /{run_id}/evidence` returns observations, findings and citations; `POST /{run_id}/cancel` requests cooperative cancellation. Those short paths are relative to the investigation collection. A single use streaming ticket from the existing auth endpoint opens `GET /{run_id}/stream?ticket=...`; the SSE stream emits allowlisted, redacted activity and terminal events. No model reasoning trace is streamed.

The LangGraph workflow runs supervisor and triage nodes, queries Loki, Prometheus, and Tempo in parallel, joins the branches, checks deployment events, retrieves Phase 06 RAG and resolved incidents, synthesizes a typed RCA report, then verifies cited observations. The verifier rejects unknown evidence and fabricated measurements; `VERIFIED` requires two independent telemetry sources. Inconclusive cases retry up to `INVESTIGATION_MAX_CYCLES` and stop at `INVESTIGATION_MAX_SECONDS`. Inconclusive runs create an incident notification. A plain Redis 7 checkpoint adapter persists graph state without RedisJSON or RediSearch. PostgreSQL stores progress, evidence, findings, citations, model usage and the final report under RLS. Cancellation is checked between graph nodes.

The deployment node currently correlates imported deployment events and versions. Git commit and Kubernetes rollout enrichment require connected source credentials and cluster data and are not claimed as verified. The human approval interrupt and remediation execution belong to Phase 08. Live Celery, PostgreSQL, Redis, Tempo, Loki, Prometheus, Qdrant, and OpenAI execution has not been tested while infrastructure is unavailable.

---

## 1. Local Backend Setup

```powershell
# From d:\OpsPilot\backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
```

Copy `.env.example` from the repository root into `backend/.env` (or export environment variables):

```powershell
Copy-Item ..\.env.example .env
```

Fill in `DATABASE_URL`, `TEST_DATABASE_URL` (separate database for tests), and a secure 32+ character `JWT_SECRET_KEY`. Never commit `.env` to Git.

---

## 2. Database & Migration Strategy

OpsPilot intentionally separates runtime and migration drivers:
- **Application Runtime:** Asynchronous PostgreSQL access via `sqlalchemy.ext.asyncio` + `asyncpg` (`postgresql+asyncpg://`).
- **Alembic Migrations:** Synchronous PostgreSQL access via `psycopg2-binary` (`postgresql://`), resolved dynamically at runtime from `get_settings().sync_database_url` inside [alembic/env.py](alembic/env.py).

Why synchronous connections for Alembic:
1. DDL migrations run sequentially in explicit transactions outside FastAPI's event loop.
2. `NullPool` ensures migration CLI processes close connections deterministically upon completion.
3. `sync_database_url` automatically targets `TEST_DATABASE_URL` when `APP_ENV=test`, keeping dev and test schemas isolated.

---

## 3. Alembic Migration Guide

Run all `alembic` commands from `d:\OpsPilot\backend` with environment variables configured (or `.env` present).

### Check Current Revision & History

```powershell
# Show the revision currently applied to the target database
alembic current

# Show full linear/branch migration history
alembic history --verbose

# Show latest head revision(s) in alembic/versions/
alembic heads
```

### Apply Migrations

```powershell
# Upgrade to the latest revision
alembic upgrade head

# Upgrade to a specific revision
alembic upgrade 0001
```

Re-running `alembic upgrade head` when already at `head` is idempotent and applies no changes.

### Generate a New Migration

1. Update or add SQLAlchemy 2.x models under `app/models/` and ensure they are exported in `app/models/__init__.py`.
2. Generate the revision using autogenerate against your local development database:

```powershell
alembic revision --autogenerate -m "describe_schema_change"
```

### Inspect a Migration Before Applying

Never apply an autogenerated migration blindly:
1. Open the newly created file in `alembic/versions/` and inspect both `upgrade()` and `downgrade()`.
2. Verify PostgreSQL-specific constructs:
   - Native PostgreSQL enums (`ENUM`) must be created **before** dependent tables and dropped **after** dependent tables in `downgrade()`, using `create_type=False` on column definitions to avoid duplicate `CREATE TYPE`.
   - Verify foreign key `ON DELETE` clauses (`RESTRICT` vs `CASCADE`), composite tenant unique keys, indexes, and `TIMESTAMPTZ` (`DateTime(timezone=True)`) types.
3. Preview the exact SQL DDL offline without touching the database:

```powershell
alembic upgrade head --sql
alembic downgrade -1 --sql
```

### Downgrade Safely

```powershell
# Step back one revision (inspect SQL with --sql first)
alembic downgrade -1

# Downgrade to a specific revision
alembic downgrade 0001
```

> **Production Warning:** Never run destructive downgrades (`downgrade base`) against shared staging or production databases without a verified backup and rollback plan. Test downgrades and re-upgrades against a disposable `TEST_DATABASE_URL` first.

### Handling Future Schema Changes

- **Additive changes first:** Prefer nullable columns or server defaults so rolling application deployments remain backward-compatible.
- **Multi-tenant constraints:** All future tenant-owned tables (`services`, `incidents`, `remediation_plans`, etc.) must include `organization_id` and composite foreign keys referencing parent `(organization_id, id)` unique constraints.
- **No `Base.metadata.create_all()` in production:** Always manage production and staging schema evolution exclusively through versioned Alembic migrations.

### Why Migrations Must Be Committed to Git

Every migration file in `alembic/versions/` represents an immutable, ordered step in database schema history:
- Ensures every developer, CI runner, and production deployment executes identical DDL transitions (`alembic_version`).
- Preserves data-backfill logic and custom PostgreSQL DDL (native enums, partial indexes, RLS policies) that ORM models alone cannot replay safely.
- Guarantees reproducible rollbacks and auditable schema change reviews in pull requests.

---

## 4. Authentication & JWT API

All passwords are hashed with **Argon2id** (`time_cost=3`, `memory_cost=65536`, `parallelism=4`, 16-byte random salt). Access tokens enforce **HS256** and expire after 15 minutes (`JWT_ACCESS_TOKEN_EXPIRE_MINUTES`).

Login issues a seven-day refresh credential. PostgreSQL stores only its SHA-256 digest, scoped to the user's organization. Rotation consumes the previous credential and preserves the original session expiry.

### `POST /api/v1/auth/register`
Atomically creates a new organization and its initial `ADMIN` user. Rejects client-supplied `role` fields (`extra="forbid"`) and duplicate emails (`HTTP 409`).

```json
// Request
{
  "full_name": "Alice Admin",
  "email": "alice@acmeops.io",
  "password": "SecurePassword123",
  "organization_name": "Acme Ops"
}

// Response (201 Created)
{
  "access_token": "<signed access JWT>",
  "token_type": "bearer",
  "expires_in": 900,
  "user": {
    "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
    "organization_id": "7ca85f64-5717-4562-b3fc-2c963f66afa7",
    "full_name": "Alice Admin",
    "email": "alice@acmeops.io",
    "role": "ADMIN",
    "is_active": true,
    "created_at": "2026-12-11T17:00:00Z",
    "updated_at": "2026-12-11T17:00:00Z"
  },
  "organization": {
    "id": "7ca85f64-5717-4562-b3fc-2c963f66afa7",
    "name": "Acme Ops",
    "created_at": "2026-12-11T17:00:00Z",
    "updated_at": "2026-12-11T17:00:00Z"
  }
}
```

### `POST /api/v1/auth/login`
```json
// Request
{
  "email": "alice@acmeops.io",
  "password": "SecurePassword123"
}

// Response (200 OK)
{
  "access_token": "<signed access JWT>",
  "refresh_token": "<opaque refresh credential>",
  "token_type": "bearer",
  "expires_in": 900,
  "user": { "...safe user profile (no password_hash)..." }
}
```

### `POST /api/v1/auth/refresh`
Send `{"refresh_token":"<credential from login or refresh>"}`. Returns a new token pair. An expired or already consumed credential returns HTTP `401`. Previously issued access tokens keep their normal expiry.

### `POST /api/v1/auth/streaming-ticket`
Send `{"incident_id":"<UUID>"}` with a bearer access token. Returns HTTP `201` with a `ticket` and `expires_in: 60`. Redis binds each single-use ticket to the requesting user, organization, and incident. The future SSE endpoint must authorize access to the incident under that identity.

### `GET /api/v1/auth/me`
Requires `Authorization: Bearer <access_token>`. Returns HTTP `200` with `UserResponse`, or RFC 7807 HTTP `401` for missing/expired/invalid tokens or deactivated accounts (`is_active=False`).

---

## 5. Role-Based Access Control (RBAC)

Centralized in [app/dependencies/rbac.py](app/dependencies/rbac.py) using the Phase 00-approved four-role model:

| Role | Intended Access Scope |
|---|---|
| `ADMIN` | Organization user & resource administration + all operational permissions |
| `SRE_LEAD` | Service/incident management, investigation execution, remediation approval, audit logs |
| `OPERATOR` | Operational incident access, investigation runs, approved remediation execution |
| `VIEWER` | Strictly read-only visibility (`org:read`, `service:read`, `incident:read`, `investigation:read`) |

Reusable dependencies: `require_roles(...)`, `require_permission(...)`, and `ensure_organization_ownership(...)`.

---

## 6. Multi-Tenant Isolation & PostgreSQL RLS

Applied in migrations `0002` and `0003`:
1. **`FORCE ROW LEVEL SECURITY`** enabled on `organizations`, `users`, and `user_sessions`. Session rows reference users through the composite tenant key.
2. **Restricted runtime DB role (`opspilot_app`):** Created with `NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`.
3. **Transaction-local binding:** `set_tenant_context(session, org_id)` requires an active transaction and sets `set_config('app.current_org_id', :org_id, true)` (`SET LOCAL` semantics). Pre-auth email lookups use `set_auth_lookup_context(session, email)`.
4. **Fail-closed default:** When `app.current_org_id` is unset, normal queries return zero rows and writes fail RLS `WITH CHECK`.
5. **Pool reset safety:** `pool_reset_on_return="rollback"` plus a `checkin` hook issuing `RESET ALL` prevents session-state contamination across pooled connections.

---

## 7. Redis & Celery Workers

- Broker & Result Backend: **Redis 7** (`REDIS_URL`).
- Worker entrypoint: [app/workers/celery_app.py](app/workers/celery_app.py) (JSON serialization only, UTC enabled, `task_acks_late=True`, 90s/120s soft/hard time limits).
- Isolated Worker DB Sessions: [app/workers/db.py](app/workers/db.py) uses dedicated synchronous connections (`NullPool`) and never shares FastAPI request `AsyncSession` instances.
- Demonstration task (`app.workers.tasks_demo.demo_ping`) & ping helper (`verify_celery_worker`).

```powershell
# Run Celery worker locally
celery -A app.workers.celery_app worker --loglevel=info --queues=default,telemetry_ingest,anomaly_queue,investigation_high,investigation_default,remediation_exec
```

---

## 8. Docker Compose Startup

From the repository root (`d:\OpsPilot`):

```powershell
Copy-Item .env.example .env
# Set the PostgreSQL passwords to random URL-safe values and set JWT_SECRET_KEY (32+ chars).
docker compose up --build -d
docker compose ps
```

The stack starts PostgreSQL and Redis, runs `alembic upgrade head` in the one-shot `migrate` service, and then starts the API and worker. The API uses the restricted database role. Check `http://localhost:8000/health/ready` for PostgreSQL and Redis readiness.

---

## 9. Running Tests

Phase 08 RCA, approval, and remediation architecture is documented in [the remediation safety guide](../docs/architecture/remediation-safety.md). Migration `0009` adds plans and append-only audit records. `SIMULATED_REMEDIATION_ENABLED` defaults to false; even when enabled, it has no effect outside development and test. The production adapter fails closed until explicitly implemented and configured.

```powershell
# From d:\OpsPilot\backend
.\.venv\Scripts\python.exe -m pytest tests -v -rs --cov=app --cov-report=term-missing
```

For the live suite, set `TEST_DATABASE_URL` to the disposable `opspilot_test` database using your Compose PostgreSQL owner credentials. The tests create and remove schema objects and switch to `opspilot_app` for RLS checks. Set `REDIS_URL` to your local Redis listener if you changed its port. Live checks skip when dependencies are unavailable.
