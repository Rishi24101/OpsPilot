# OpsPilot – Backend Architecture Specification

**Document Version:** 1.1.0  
**Status:** Approved Architectural Blueprint (Phase 00 - Reviewed & Corrected)  
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-11-18  

---

## 1. Architectural Paradigm: Modular Monolith with Asynchronous Workers

OpsPilot adopts a **Modular Monolith** architecture pattern for its backend services, powered by **Python 3.11+**, **FastAPI**, **SQLAlchemy 2.x (asyncpg)**, **PostgreSQL 16**, **Redis 7**, and **Celery 5.x**. (RabbitMQ is excluded from the initial scope to maintain an efficient operational footprint).

```
+--------------------------------------------------------------------------------------------------+
|                                    FASTAPI MODULAR MONOLITH                                      |
|                                                                                                  |
|  +-------------------+  +--------------------+  +--------------------+  +---------------------+  |
|  |   Auth & Tenant   |  |  Service Registry  |  | Telemetry Ingest   |  | Incident Management |  |
|  |     Module        |  |      Module        |  |     Module         |  |      Module         |  |
|  +-------------------+  +--------------------+  +--------------------+  +---------------------+  |
|                                                                                                  |
|  +-------------------+  +--------------------+  +--------------------+  +---------------------+  |
|  |   RAG Knowledge   |  |   Agentic Multi-   |  |     Controlled     |  | Recovery & Verify   |  |
|  |   Retrieval Mod   |  |   Investigation    |  |  Remediation Mod   |  |      Module         |  |
|  +-------------------+  +--------------------+  +--------------------+  +---------------------+  |
|                                                                                                  |
|                     SQLAlchemy 2.x Async Engine  |  In-Memory Domain Event Bus                    |
+--------------------------------------------------------------------------------------------------+
          |                                  |                                     |
          v                                  v                                     v
+-------------------+              +-------------------+                 +-------------------+
|    PostgreSQL 16  |              |      Redis 7      |                 | Qdrant Vector DB  |
|  (Relational DB)  |              | (Cache, Streams,  |                 | (Dense 1536 dim,  |
|                   |              |  Pub/Sub, Celery) |                 |  Knowledge Base)  |
+-------------------+              +-------------------+                 +-------------------+
                                             |
                                             v
+--------------------------------------------------------------------------------------------------+
|                                    CELERY WORKER PROCESSES                                       |
|                                                                                                  |
|  [Queue: telemetry_ingest]   [Queue: anomaly_queue]    [Queue: investigation_default] [Queue: remediation_exec] |
|  - Stream batch parsing      - Rolling Z-Score / IQR   - LangGraph Workflow Runner  - Sandbox Run |
|  - Regex/NER PII scrubbing   - Isolation Forest rank   - Parallel Sub-Agent Tools   - Health Verif|
+--------------------------------------------------------------------------------------------------+
```

---

## 2. Telemetry Buffering and Task Queue Responsibilities

To guarantee that high-frequency telemetry spikes do not starve the FastAPI event loop or overload the database, OpsPilot implements a strictly partitioned buffering and queuing model:

```
[Target Application Telemetry Webhooks]
                    |
                    v (HTTP POST /api/v1/telemetry/events)
+-------------------------------------------------------+
| FastAPI Web Process (Async Ingestion)                 |
| - Fast authentication via API key                     |
| - Rapid payload validation (Pydantic v2)              |
| - Appends batch directly to Redis Stream:             |
|   XADD telemetry_stream * payload <json>              |
| - Returns HTTP 202 Accepted (< 10ms response time)    |
+-------------------------------------------------------+
                    |
                    v (Redis Stream: telemetry_stream)
+-------------------------------------------------------------------------------------+
| Celery Task Queues & Workers                                                        |
|                                                                                     |
| 1. Queue: telemetry_ingest (Concurrency: 8)                                          |
|    - Task: process_telemetry_batch                                                  |
|    - Dequeues from Redis stream, executes PII redaction, normalizes timestamps      |
|    - Dispatches anomaly check to anomaly_queue                                      |
|                                                                                     |
| 2. Queue: anomaly_queue (Concurrency: 4)                                            |
|    - Task: evaluate_metric_anomalies                                                |
|    - Computes rolling Z-scores and executes Isolation Forest inference             |
|    - If anomaly corroborated, dispatches incident creation event                    |
|                                                                                     |
| 3. Queues: investigation_high and investigation_default                                      |
|    - Task: run_investigation_graph                                                  |
|    - Executes LangGraph multi-agent workflow, managing RedisSaver checkpointing     |
|                                                                                     |
| 4. Queue: remediation_exec (Concurrency: 2)                                        |
|    - Task: execute_sandboxed_remediation & verify_recovery                          |
|    - Launches ephemeral Docker runner for approved actions, probes post-fix health  |
+-------------------------------------------------------------------------------------+
```

### Queue Routing Configuration
```python
CELERY_TASK_ROUTES = {
    "app.workers.tasks_telemetry.*": {"queue": "telemetry_ingest"},
    "app.workers.tasks_anomaly.*": {"queue": "anomaly_queue"},
    "app.workers.tasks_investigation.high_priority": {"queue": "investigation_high"},
    "app.workers.tasks_investigation.*": {"queue": "investigation_default"},
    "app.workers.tasks_remediation.*": {"queue": "remediation_exec"},
}
```

---

## 3. Database Access Patterns & Safe RLS Connection Management

### 3.1 AsyncPG Connection Pooling
FastAPI utilizes `create_async_engine` from SQLAlchemy 2.x paired with `asyncpg`:
- **Pool Size:** 20 connections per API replica; **Max Overflow:** 10.
- **Pool Pre-ping:** Enabled (validates connection vitality).

### 3.2 Safe Row-Level Security (RLS) Context Management
When connection pooling is used, setting connection-level session variables (e.g. `SET app.current_org_id = '...'`) can leak across requests if a connection returns to the pool with stale state.

**OpsPilot prevents session context leakage through a two-layer mechanism:**
1. **Transaction-Scoped `SET LOCAL`:**
   Every tenant-scoped database operation executes within an explicit transaction block using `SET LOCAL`:
   ```python
   async with session_factory() as session:
       async with session.begin():
           # SET LOCAL applies strictly to the current transaction
           await session.execute(
               text("SET LOCAL app.current_org_id = :org_id"),
               {"org_id": str(current_user.organization_id)}
           )
           # Execute domain queries...
           # When transaction commits or rolls back, app.current_org_id is automatically cleared
   ```
2. **Pool Check-in Cleanup Hook (Defense-in-Depth):**
   A connection pool listener (`@event.listens_for(engine.sync_engine, "checkin")`) issues `RESET ALL` whenever a connection returns to the pool and invalidates the connection if reset fails.

---

## 4. Authentication, Password Hashing & Real-Time SSE Transport

### 4.1 Standardized Password Hashing: Argon2id
To eliminate technology conflicts, OpsPilot standardizes exclusively on **Argon2id** (the OWASP recommended password hashing standard) configured with:
- Time cost: 3 iterations
- Memory cost: 65,536 KiB (64 MiB)
- Parallelism: 4 lanes
- Cryptographic salt: 16 bytes secure random per user

### 4.2 Server-Sent Events (SSE) Transport Architecture
The frontend receives live updates on agent reasoning, tool execution, and incident status via Server-Sent Events (`text/event-stream`):
- **Primary Authentication Transport:** Standard `Authorization: Bearer <token>` header. Supported in modern frontend SPAs using `@microsoft/fetch-event-source`.
- **Browser EventSource Fallback (Streaming Tickets):** For native browser environments that cannot supply custom headers to `EventSource`, the client calls:
  `POST /api/v1/auth/streaming-ticket` $\rightarrow$ returns a short-lived (60-second), single-use cryptographic ticket. The client connects via `GET /api/v1/incidents/{id}/investigations/stream?ticket=<ticket>`. The ticket is immediately redeemed and invalidated upon connection establishment.

---

## 5. Frontend State Management Separation of Concerns

To prevent architectural ambiguity in client-side state:
- **Server State (TanStack Query v5):** Owns all remote data fetching, caching, deduplication, background re-fetching, and optimistic updates (incidents, services, investigation findings, RCA reports, audit logs).
- **Client UI State (Zustand):** Strictly limited to ephemeral client-only UI state: sidebar collapse status, active timeline zoom level, modal open/close states, and search input text.

---

## 6. Directory Layout

```
backend/
├── alembic/                          # Database migrations
│   ├── env.py
│   └── versions/                     # Migration scripts
├── app/
│   ├── main.py                       # FastAPI application entrypoint & lifespan
│   ├── core/                         # Global infrastructure
│   │   ├── config.py                 # Pydantic Settings
│   │   ├── database.py               # Async SQLAlchemy engine & safe RLS hooks
│   │   ├── redis.py                  # Redis connection pools & stream clients
│   │   ├── security.py               # Argon2id hashing & JWT operations
│   │   └── events.py                 # Async in-memory domain event dispatcher
│   ├── modules/                      # Encapsulated domain modules
│   │   ├── auth/                     # Users, sessions, streaming tickets
│   │   ├── services/                 # Service registry & dependency map
│   │   ├── telemetry/                # Ingestion, Redis stream buffer, PII redaction
│   │   ├── anomalies/                # Z-Score, IQR, Isolation Forest rank scoring
│   │   ├── incidents/                # Incident state machine & deduplication
│   │   ├── rag/                      # Document loaders & Qdrant vector client
│   │   ├── agents/                   # LangGraph investigation graph & workers
│   │   ├── remediation/              # Allowlisted typed actions & sandbox runner
│   │   ├── verification/             # Fresh telemetry recovery evaluator
│   │   └── audit/                    # Append-only audit logger
│   ├── models/                       # SQLAlchemy ORM declarative models
│   └── workers/                      # Celery worker configuration & task queues
│       ├── celery_app.py             # Celery instantiation & queue routes
│       ├── tasks_telemetry.py        # Stream consumption & PII stripping
│       ├── tasks_anomaly.py          # ML anomaly detection
│       ├── tasks_investigation.py    # LangGraph multi-agent execution
│       └── tasks_remediation.py      # Sandbox execution & verification
├── tests/
└── pyproject.toml
```
