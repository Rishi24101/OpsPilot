# OpsPilot – Architecture Decision Records (ADRs)

**Document Version:** 1.1.0  
**Status:** Approved Architectural Blueprint (Phase 00 - Reviewed & Corrected)  
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-11-18  

---

## Index of Architecture Decision Records

- [ADR-001: Architectural Style – Modular Monolith with Asynchronous Celery/Redis Workers](#adr-001-architectural-style--modular-monolith-with-asynchronous-celeryredis-workers)
- [ADR-002: Backend Framework – FastAPI (Python 3.11+) with Asyncpg](#adr-002-backend-framework--fastapi-python-311-with-asyncpg)
- [ADR-003: Agentic Orchestration Engine – LangGraph with Redis Checkpointing](#adr-003-agentic-orchestration-engine--langgraph-with-redis-checkpointing)
- [ADR-004: Relational Database – PostgreSQL 16 with Composite Tenant Keys & Safe RLS](#adr-004-relational-database--postgresql-16-with-composite-tenant-keys--safe-rls)
- [ADR-005: Vector Database – Qdrant with Single Standardized Dense Embeddings](#adr-005-vector-database--qdrant-with-single-standardized-dense-embeddings)
- [ADR-006: Anomaly Detection Architecture – Hybrid Rules, Statistics, and Uncalibrated Isolation Forest](#adr-006-anomaly-detection-architecture--hybrid-rules-statistics-and-uncalibrated-isolation-forest)
- [ADR-007: Remediation Execution Model – 100% Human-in-the-Loop (HITL) with Plan Integrity Hashing](#adr-007-remediation-execution-model--100-human-in-the-loop-hitl-with-plan-integrity-hashing)
- [ADR-008: Telemetry & Observability Foundation – OpenTelemetry, Prometheus, Loki, and Tempo](#adr-008-telemetry--observability-foundation--opentelemetry-prometheus-loki-and-tempo)
- [ADR-009: Frontend SPA Stack – React 18, TypeScript, Vite, and TanStack Query](#adr-009-frontend-spa-stack--react-18-typescript-vite-and-tanstack-query)
- [ADR-010: Security – Argon2id Password Hashing and Header-Based SSE with Streaming Tickets](#adr-010-security--argon2id-password-hashing-and-header-based-sse-with-streaming-tickets)
- [ADR-011: Local Infrastructure – Resource-Aware Docker Compose Profiles](#adr-011-local-infrastructure--resource-aware-docker-compose-profiles)

---

### ADR-001: Architectural Style – Modular Monolith with Asynchronous Celery/Redis Workers

#### Status: ACCEPTED (UPDATED)

#### Context
Building an incident investigation platform requires high velocity, cross-domain state management (incidents, investigations, remediations, audit logs), and rapid local testing. Splitting the system into microservices prematurely would introduce massive distributed transaction complexity and unnecessary networking overhead. Furthermore, introducing multiple message brokers (e.g. RabbitMQ + Redis) adds operational complexity.

#### Decision
Implement OpsPilot as a **Modular Monolith** in FastAPI coupled exclusively with **Redis 7 and Celery 5.x** for task queues and stream buffering. RabbitMQ is explicitly excluded from the initial scope.

#### Consequences & Trade-offs
- **Positive:** Unified codebase, single migration pipeline via Alembic, streamlined local Docker deployment using Redis for both stream ingestion and worker queues.
- **Negative:** Shared database instance; mitigated by strict module boundaries and composite tenant keys.

---

### ADR-003: Agentic Orchestration Engine – LangGraph with Redis Checkpointing

#### Status: ACCEPTED (UPDATED)

#### Context
Multi-agent incident investigation requires non-linear execution: parallel fan-out (concurrently analyzing logs, metrics, and traces), synchronization barriers before correlation, cyclic re-investigation when evidence is inconclusive, state persistence, and deterministic pause-for-human-approval gates.

#### Decision
Adopt **LangGraph** with a **RedisSaver checkpointer**:
- Parallel fan-out from Triage to Log, Metric, and Trace analysis agents.
- Join barrier at `sync_telemetry` before Deployment analysis.
- Conditional routing after RCA: promote to remediation, re-investigate (if iterations < 3), or escalate.
- Mandatory `interrupt_before=["execute_remediation"]` to enforce human approval.

#### Consequences & Trade-offs
- **Positive:** Deterministic state machine, graph serializes cleanly into Redis under `thread_id = "incident_" + incident_id`, seamless graph resumption via `ainvoke(None)` upon operator approval.
- **Negative:** Requires strict Pydantic/TypedDict state schema maintenance.

---

### ADR-004: Relational Database – PostgreSQL 16 with Composite Tenant Keys & Safe RLS

#### Status: ACCEPTED (UPDATED)

#### Context
In multi-tenant systems, single-column foreign keys (e.g. `service_id REFERENCES services(id)`) can allow accidental cross-tenant references if validation fails. Furthermore, connection poolers can bleed RLS session variables across requests.

#### Decision
Enforce **Composite Foreign Keys** `(organization_id, target_id)` across all parent-child relationships, paired with PostgreSQL Row-Level Security (RLS). Manage RLS session state strictly using **`SET LOCAL app.current_org_id = :org_id;` inside explicit transaction blocks**, ensuring automatic reset upon commit or rollback.

#### Consequences & Trade-offs
- **Positive:** Mathematical elimination of cross-organization data contamination at the database engine level; zero connection pool bleeding.
- **Negative:** Requires composite unique indexes on parent tables and slightly more verbose foreign key definitions.

---

### ADR-005: Vector Database – Qdrant with Single Standardized Dense Embeddings

#### Status: ACCEPTED (UPDATED)

#### Context
The RAG Knowledge Base requires indexing operational runbooks, post-mortems, and technical manuals. Mentioning multiple embedding models with conflicting dimensions creates deployment ambiguity and vector search failures.

#### Decision
Standardize exclusively on **OpenAI `text-embedding-3-small` (1536 dimensions)** for the initial implementation. Configure Qdrant collection vector size strictly to `1536`. Implement simple, robust dense cosine similarity search with mandatory `organization_id` payload filtering. Hybrid search (BM25) and cross-encoder reranking are marked as optional Phase 06 enhancements.

#### Consequences & Trade-offs
- **Positive:** 100% predictable vector dimensions, high semantic retrieval quality, clean tenant isolation, low memory footprint.
- **Negative:** Requires external OpenAI embedding API access; can be swapped cleanly to an open-source model in a single configuration line if air-gapped deployment is required.

---

### ADR-007: Remediation Execution Model – 100% Human-in-the-Loop (HITL) with Plan Integrity Hashing

#### Status: ACCEPTED (UPDATED)

#### Context
Allowing autonomous remediation in production without human oversight poses catastrophic risks of outage amplification. Furthermore, parameter tampering or race conditions could alter approved actions between authorization and execution.

#### Decision
Enforce a **100% Human-in-the-Loop Policy** for all remediation actions in Version 1.0. All actions require approval from an authenticated `SRE_LEAD` or `ADMIN`. Bind approvals cryptographically to a **SHA-256 `plan_hash`** of the normalized action parameters; any parameter change invalidates the approval token. Execute actions strictly inside ephemeral, capability-dropped local Docker sandboxes.

#### Consequences & Trade-offs
- **Positive:** Total operational safety, zero unauthorized code execution, zero risk of parameter tampering.
- **Negative:** Adds a mandatory human step before resolution (acceptable for enterprise SRE platforms).

---

### ADR-010: Security – Argon2id Password Hashing and Header-Based SSE with Streaming Tickets

#### Status: ACCEPTED (NEW)

#### Context
Conflicting password hashing algorithms create schema fragmentation. Additionally, streaming real-time agent updates over SSE in browser SPAs requires secure authentication without exposing long-lived JWTs in URL query strings.

#### Decision
1. Standardize exclusively on **Argon2id** for password hashing.
2. Deliver SSE updates over HTTP using `@microsoft/fetch-event-source` with the standard `Authorization: Bearer <token>` header. For browser fallback environments lacking custom header support, implement single-use, 60-second **Streaming Tickets** issued via `POST /api/v1/auth/streaming-ticket`.

#### Consequences & Trade-offs
- **Positive:** OWASP-standard credential storage; secure SSE transport preventing token leakage in proxy access logs.
- **Negative:** Requires an extra lightweight ticket endpoint for native browser EventSource clients.

---

### ADR-011: Local Infrastructure – Resource-Aware Docker Compose Profiles

#### Status: ACCEPTED (NEW)

#### Context
Running the full OpsPilot platform, the observability stack, and the sample e-commerce application simultaneously requires 8+ GB of RAM, which can overwhelm developer laptops during everyday feature development.

#### Decision
Partition `docker-compose.yml` into three granular profiles:
- `core`: FastAPI API, Celery worker, PostgreSQL, Redis, Qdrant, React frontend (~2.5 GB RAM).
- `observability`: OTel Collector, Prometheus, Loki, Tempo, Grafana (~2.0 GB RAM).
- `target-app`: User, Product, Order, Payment services, and DB (~1.5 GB RAM).

#### Consequences & Trade-offs
- **Positive:** Developers can work on core logic using `< 3 GB` RAM by running `docker compose --profile core up -d`, activating the observability suite only when testing end-to-end telemetry.
- **Negative:** Requires passing `--profile` flags when starting Docker Compose.
