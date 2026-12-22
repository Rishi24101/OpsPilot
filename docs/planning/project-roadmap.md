# OpsPilot – Project Roadmap (Phases 00 – 10)

**Document Version:** 1.0.0  
**Status:** Approved Architectural Blueprint (Phase 00)  
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-11-18  

---

## 1. Project Vision and Phased Execution Model

OpsPilot is engineered through eleven structured, milestone-driven phases. Each phase represents a self-contained, testable, and demonstrable engineering increment, ensuring that architectural integrity and security guardrails are established before building dependent analytical and agentic capabilities.

```
+-------------------------------------------------------------------------------------------------------+
|                                    OPSPILOT PHASE ROADMAP TIMELINE                                    |
+-------------------------------------------------------------------------------------------------------+
| Phase 00: Architecture & Blueprint (Completed in current sprint)                                      |
|    |                                                                                                  |
|    v                                                                                                  |
| Phase 01: Backend Foundation & Auth  -------------------------------+                                 |
|    |                                                                |                                 |
|    v                                                                |                                 |
| Phase 02: Sample E-Commerce Target App                              |                                 |
|    |                                                                |                                 |
|    v                                                                v                                 |
| Phase 03: Observability & Telemetry (OTel/Prom/Loki/Tempo) --> Phase 06: RAG Knowledge Base (Qdrant)  |
|    |                                                                |                                 |
|    v                                                                |                                 |
| Phase 04: ML Anomaly Detection (Rules + Z-Score + IsoForest)        |                                 |
|    |                                                                |                                 |
|    v                                                                v                                 |
| Phase 05: Incident Management Core --------------------------> Phase 07: LangGraph Multi-Agent Engine |
|                                                                     |                                 |
|                                                                     v                                 |
|                                                                Phase 08: Remediation & Verification   |
|                                                                     |                                 |
|                                                                     v                                 |
|                                                                Phase 09: React TypeScript Frontend    |
|                                                                     |                                 |
|                                                                     v                                 |
|                                                                Phase 10: Testing, Security & Deploy   |
+-------------------------------------------------------------------------------------------------------+
```

---

## 2. Phase-by-Phase Roadmap Details

---

### Phase 00 – Architecture and Project Blueprint
- **Objective:** Establish complete technical architecture, component designs, data schemas, REST API contracts, security models, and formal engineering documentation without premature application code.
- **Key Tasks:**
  1. Author system overview, backend, frontend, multi-agent, RAG, database, API, security, and deployment architecture specifications.
  2. Create 9 comprehensive Mermaid diagrams and render vector SVGs.
  3. Define 11-phase project roadmap, work breakdown structure (WBS), acceptance criteria, and risk register.
  4. Initialize `.gitignore`, `README.md`, and `CONTRIBUTING.md`.
- **Deliverables:** Complete documentation tree in `docs/` and root repository files.
- **Dependencies:** None.
- **Acceptance Criteria:** All 10 architecture documents, 9 source diagrams, 9 rendered SVGs, and 4 planning documents approved by SRE Lead.
- **Testing Requirements:** Markdown linting, diagram syntactic validity check.

---

### Phase 01 – Backend Foundation and Authentication
- **Objective:** Initialize Python 3.11+ FastAPI modular monolith, PostgreSQL 16 database, Alembic migration harness, Redis 7 caching and Celery worker infrastructure, JWT authentication, and RBAC.
- **Key Tasks:**
  1. Configure `pyproject.toml` with FastAPI, SQLAlchemy 2.0, Pydantic v2, asyncpg, Celery, and Redis.
  2. Implement database engine, session lifecycle dependency, and base models with UUID primary keys and audit timestamps.
  3. Author Alembic migrations for `organizations` and `users` tables.
  4. Implement Argon2id password hashing, JWT token generation, refresh token rotation, and RBAC dependency guards.
  5. Configure Redis connection pool and Celery task routing queues.
- **Deliverables:** Working FastAPI application with `/api/v1/auth/login`, `/me`, and Celery worker startup scripts.
- **Dependencies:** Phase 00 architecture approval.
- **Acceptance Criteria:** Successful token generation, RBAC permission enforcement, 100% passing tests for auth endpoints.
- **Testing Requirements:** Pytest unit tests for password hashing and JWT claims; integration tests via HTTPX against test PostgreSQL container.

---

### Phase 02 – Sample E-Commerce Target Application
- **Objective:** Build a realistic multi-tier microservice target that generates synthetic commerce traffic, propagates trace context, and exposes authenticated development fault controls.
- **Key Tasks:**
  1. Implement User Service, Product Catalog Service, Order Service, and Payment Service.
  2. Maintain independently versioned PostgreSQL databases and coordinate checkout with durable order state and idempotent operations.
  3. Generate seed-driven browsing, registration, checkout and status traffic at configurable rates and bursts.
  4. Inject expiring failures with strict limits for latency, CPU and memory consumption and simulated database and dependency timeouts.
- **Deliverables:** Runnable target stack and [Phase 02 guide](../phase-02-target-app.md).
- **Dependencies:** Phase 01.
- **Acceptance Criteria:** Target application handles simulated user traffic; chaos trigger APIs reliably induce expected failure modes.
- **Testing Requirements:** Integration tests for checkout flows; unit tests verifying chaos injection endpoints return expected error codes.

---

### Phase 03 – Observability and Telemetry Stack
- **Objective:** Deploy OpenTelemetry Collector, Prometheus, Grafana Loki, Grafana Tempo, and Grafana dashboards; instrument target microservices with OTel SDKs.
- **Key Tasks:**
  1. Configure `docker-compose.yml` for OTel Collector, Prometheus, Loki, Tempo, and Grafana.
  2. Instrument sample e-commerce services with OpenTelemetry Python SDK (automatic instrumentation of FastAPI, SQLAlchemy, HTTPX).
  3. Configure Prometheus scraping targets and metric alerting rules (Golden Signals: Error rate, P95/P99 latency, request volume, DB pool).
  4. Configure structured JSON logging with trace context correlation (`trace_id`, `span_id`).
  5. Provision baseline Grafana dashboards for cluster-wide and per-service observability.
- **Deliverables:** Fully functioning telemetry pipeline aggregating metrics, logs, and distributed traces.
- **Dependencies:** Phase 02.
- **Acceptance Criteria:** Logs in Loki contain valid `trace_id` tags linking directly to Tempo trace spans; Prometheus displays real-time Golden Signals.
- **Testing Requirements:** End-to-end telemetry verification test checking metrics in Prometheus and logs in Loki during traffic generation.

---

### Phase 04 – ML Anomaly Detection Engine
- **Objective:** Build a hybrid anomaly detection pipeline combining deterministic rule-based thresholds, statistical rolling Z-score/IQR detectors, and unsupervised Isolation Forest models with uncalibrated anomaly scores.
- **Key Tasks:**
  1. Implement telemetry ingestion webhook in FastAPI with automated PII redaction (regex + NER).
  2. Build feature engineering pipeline aggregating request count, 5xx error rate, P95 latency, CPU, and DB pool utilization over 1-minute and 5-minute rolling windows.
  3. Implement statistical baseline detector (rolling mean, rolling standard deviation, Z-score thresholds).
  4. Train unsupervised Scikit-learn `IsolationForest` on non-anomalous baseline telemetry; implement inference worker in Celery.
  5. Implement anomaly scoring policy (normalizing raw scores to $[0, 1]$ rank indicators; requiring multi-signal corroboration before alerting).
- **Deliverables:** Anomaly detection service running in Celery, dispatching validated anomaly alerts.
- **Dependencies:** Phase 03.
- **Acceptance Criteria:** Detector identifies injected DB connection leak and latency spikes within 60 seconds; zero false alarms on clean baseline traffic.
- **Testing Requirements:** Unit tests on feature extractors and PII scrubbers; benchmark tests measuring detection precision and recall against synthetic telemetry datasets.

---

### Phase 05 – Incident Management Core
- **Objective:** Implement the central incident management service, state machine transitions, deduplication windowing, severity scoring, and alert correlation.
- **Key Tasks:**
  1. Author Alembic migrations for `services`, `incidents`, `evidence_records`, and `audit_logs` tables.
  2. Implement Service Registry CRUD endpoints and topology dependency graphs.
  3. Implement incident deduplication engine aggregating burst alerts within a 5-minute sliding window into a single P1–P4 incident.
  4. Implement strict incident state machine transitions (`DETECTED` $\rightarrow$ `INVESTIGATING` $\rightarrow$ `DIAGNOSED` $\rightarrow$ `REMEDIATION_PENDING` $\rightarrow$ `REMEDIATING` $\rightarrow$ `VERIFYING` $\rightarrow$ `RESOLVED` / `CLOSED` / `ESCALATED`).
  5. Implement notification broker dispatching real-time updates to Redis Pub/Sub for frontend streaming.
- **Deliverables:** Comprehensive Incident Management API (`/api/v1/incidents`).
- **Dependencies:** Phase 01, Phase 04.
- **Acceptance Criteria:** Burst of 50 alerts collapses into 1 incident; invalid state transitions are rejected with HTTP 400.
- **Testing Requirements:** State machine unit tests covering all valid and invalid transitions; concurrency tests for alert deduplication.

---

### Phase 06 – RAG Knowledge Base
- **Objective:** Deploy Qdrant vector database, build operational document ingestion pipeline, implement semantic and header chunking, configure single dense embedding model (`text-embedding-3-small`, 1536 dim), and enforce strict multi-tenant metadata pre-filtering.
- **Key Tasks:**
  1. Provision Qdrant container and configure `opspilot_knowledge_base` dense collection (1536 dimensions, Cosine distance).
  2. Ingest operational runbooks, post-mortems, architecture specifications, and rollback SOPs.
  3. Implement Markdown header and semantic chunkers with metadata enrichment (`organization_id`, `service_names`, `doc_type`).
  4. Implement dense vector search querying `text-embedding-3-small` embeddings with mandatory `organization_id` tenant pre-filtering.
  5. Implement context assembler returning top 3 relevant chunks with strict source attribution (`doc_id`, `source_file`, `section_header`).
  6. Architecture hook: Prepare collection schema for optional Phase 06 hybrid search (BM25) and cross-encoder reranking.
- **Deliverables:** RAG search service and document ingestion CLI (`/api/v1/knowledge-base`).
- **Dependencies:** Phase 01.
- **Acceptance Criteria:** Query for "DB connection pool starvation" retrieves the Order Service runbook with $> 0.85$ relevance score within 300ms; cross-tenant queries return zero results.
- **Testing Requirements:** Retrieval precision/recall evaluation against golden test queries; metadata filtering unit tests.

---

### Phase 07 – LangGraph Multi-Agent Investigation Engine
- **Objective:** Implement the stateful multi-agent investigation graph using LangGraph, orchestrating Supervisor, Triage, parallel telemetry agents (Log, Metric, Trace), a join barrier, Deployment Agent, and RCA Synthesis with Redis checkpointer persistence.
- **Key Tasks:**
  1. Define `InvestigationState` TypedDict and reducer functions with auditable timeline fields (suppressing private reasoning tokens).
  2. Implement Supervisor Agent and routing logic with iteration bounds (max 3 cycles).
  3. Implement Triage Agent scoping time windows and blast radius.
  4. Implement Log Analysis Agent (Loki LogQL), Metric Analysis Agent (Prometheus PromQL), and Trace Analysis Agent (Tempo TraceQL) running in parallel branches.
  5. Implement explicit `sync_telemetry` barrier join node merging evidence pools before deployment correlation.
  6. Implement Deployment Analysis Agent correlating Git commits and Kubernetes rollouts.
  7. Implement Root Cause Analysis (RCA) Agent synthesizing Observed Facts, Correlations, Hypotheses, and Verified Root Causes grounded by RAG context, supporting Inconclusive Findings.
  8. Implement real-time SSE streaming emitting auditable agent activity, tool calls, and discovered evidence (suppressing private chain-of-thought tokens).
- **Deliverables:** Full multi-agent investigation workflow dispatched via Celery (`/api/v1/incidents/{id}/investigations`).
- **Dependencies:** Phase 03, Phase 05, Phase 06.
- **Acceptance Criteria:** Multi-agent run completes within 90 seconds; produces structured RCA report with distinct facts, hypotheses, and verified cause; private CoT is suppressed from stream.
- **Testing Requirements:** Mock tool tests simulating Loki/Prometheus responses; deterministic evaluation of RCA outputs against known failure scenarios.

---

### Phase 08 – Controlled Remediation and Recovery Verification
- **Objective:** Build the Remediation Recommendation Agent, allowlisted typed action registry, 100% Human-in-the-Loop approval gate with plan parameter hash binding, ephemeral Docker execution sandbox, and Recovery Verification Agent.
- **Key Tasks:**
  1. Author Alembic migrations for `remediation_plans`, `approval_requests`, `remediation_executions`, and `verification_results` with composite tenant foreign keys.
  2. Implement Allowlisted Action Registry (`RestartPodAction`, `RollbackDeploymentAction`, `ScaleReplicasAction`, `FlushRedisCacheAction`).
  3. Enforce 100% Human-in-the-Loop policy: All actions require approval from `SRE_LEAD` or `ADMIN`. Zero autonomous production remediation.
  4. Implement plan parameter integrity hashing (SHA-256 `plan_hash`); verify hash at approval time to prevent parameter tampering.
  5. Implement LangGraph interrupt breakpoint and RedisSaver checkpointer resumption via `ainvoke(None)` upon operator sign-off.
  6. Implement ephemeral Docker sandbox runner with dropped Linux capabilities (`CAP_DROP_ALL`), read-only root FS, zero host mounts, and 120s timeout.
  7. Implement Recovery Verification Agent sampling fresh post-remediation metrics (error rate $< 0.1\%$, P95 latency baseline, health endpoint) and comparing against pre-incident baselines.
- **Deliverables:** Remediation approval and execution engine with automatic verification.
- **Dependencies:** Phase 05, Phase 07.
- **Acceptance Criteria:** Unallowlisted actions are blocked; 100% of actions pause for human token approval; plan hash mismatch rejects execution; verified recovery transitions incident to `RESOLVED`.
- **Testing Requirements:** Security unit tests verifying sandbox privilege isolation; end-to-end test of rollback execution and recovery verification.

---

### Phase 09 – React TypeScript Frontend Application
- **Objective:** Build the single-page web console in React 18, TypeScript, Vite, Tailwind CSS, TanStack Query, and Recharts, delivering all 12 operational views and an auditable investigation timeline.
- **Key Tasks:**
  1. Scaffold frontend structure with Vite, Tailwind CSS, and TanStack Query.
  2. Implement layout shell (Sidebar, Header, TenantSelector, Toast system).
  3. Build Overview Dashboard with Golden Signal metric charts and service status grid.
  4. Build Incident Management table with status tabs and severity badges.
  5. Build Auditable Real-Time Investigation Timeline with SSE streaming hook (`@microsoft/fetch-event-source` with Bearer auth) displaying agent activity, tool calls, and discovered evidence (suppressing private reasoning tokens).
  6. Build Root Cause Analysis view with explicit breakdown of Facts, Correlations, Hypotheses, and Verified Cause.
  7. Build Remediation Center with parameter diff viewers, plan hash verification, and Human-in-the-Loop approval modal.
  8. Build Service Registry, Historical Post-Mortems, Knowledge Base, User Admin, Audit Logs, and Settings views.
- **Deliverables:** Fully styled, responsive production React SPA connecting to FastAPI backend.
- **Dependencies:** Phase 01 through Phase 08 API endpoints.
- **Acceptance Criteria:** Real-time investigation stream updates without page refresh; operator can review diff and approve remediation within 3 clicks; private chain-of-thought is suppressed.
- **Testing Requirements:** Component unit tests via Vitest / React Testing Library; end-to-end UI workflow tests via Playwright.

---

### Phase 10 – Testing, Evaluation, Security Hardening and Deployment
- **Objective:** Execute comprehensive end-to-end integration tests, load tests, security penetration audits, implement the 8-dimension evaluation benchmark suite, and prepare production AWS deployment manifests.
- **Key Tasks:**
  1. Implement end-to-end automated test suite simulating full lifecycle: Traffic $\rightarrow$ Fault Injection $\rightarrow$ Detection $\rightarrow$ Investigation $\rightarrow$ Approval $\rightarrow$ Remediation $\rightarrow$ Verification.
  2. Conduct load tests with Locust / k6 validating 5,000 telemetry events/sec ingestion throughput.
  3. Execute quality evaluations across all 8 dimensions defined in [docs/planning/evaluation-strategy.md](evaluation-strategy.md) (ML precision/recall, deduplication ratio, Hit Rate@3, diagnostic concordance, zero unallowlisted actions).
  4. Perform security audit: PII sanitization efficacy, prompt injection resilience, Docker sandbox escape testing, and OWASP Top 10 API checks.
  5. Author production AWS deployment manifests (Terraform / CloudFormation / ECS task definitions).
- **Deliverables:** Production-ready OpsPilot platform with complete test coverage reports, measured evaluation benchmarks, and AWS deployment assets.
- **Dependencies:** Phases 01 through 09.
- **Acceptance Criteria:** Code test coverage $> 85\%$; zero critical vulnerabilities in Trivy container scan; full recovery cycle validated against chaos testbed.
- **Testing Requirements:** Automated CI pipeline in GitHub Actions running pytest, Playwright, Locust, and security scanners.
