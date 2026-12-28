# OpsPilot – Phase Acceptance Criteria & Definition of Done (DoD)

**Document Version:** 1.0.0  
**Status:** Approved Architectural Blueprint (Phase 00)  
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-11-18  

---

## 1. Global Definition of Done (DoD)

For any phase deliverable to be certified as complete, it must satisfy the following global criteria:
1. **Zero Regression:** All existing automated tests continue to pass without errors or skipped assertions.
2. **Strict Static Typing:** Python code passes `mypy --strict` with zero type errors. Frontend TypeScript code passes `tsc --noEmit` with zero errors.
3. **Style & Lint Compliance:** Python code complies with `ruff check` and `black --check`. Frontend code passes `eslint` and `prettier`.
4. **Code Coverage Standard:** Minimum of **85% line and branch test coverage** across all newly implemented business logic modules.
5. **No Secret Leaks:** Static security analysis (`trufflehog` / `git-secrets`) confirms zero committed API keys, tokens, or plaintext credentials.
6. **Documentation Synchronization:** Architecture documentation and diagrams are updated to reflect any approved schema or design modifications.

---

## 2. Phase-by-Phase Acceptance Criteria

---

### Phase 00 – Architecture and Project Blueprint
- [x] Complete set of 10 architecture specification documents authored in `docs/architecture/`.
- [x] All 9 system diagrams authored in source Mermaid syntax (`docs/diagrams/source/*.mmd`).
- [x] All 9 rendered vector SVG diagrams generated in `docs/diagrams/rendered/*.svg`.
- [x] Comprehensive project roadmap, implementation plan, acceptance criteria, and risk register authored in `docs/planning/`.
- [x] Root `README.md`, `.gitignore`, and `CONTRIBUTING.md` created.
- [x] Planned components explicitly distinguished from implemented components.
- [x] Epistemic classification rules (Observed Facts vs Correlations vs Hypotheses vs Verified Causes) explicitly specified.
- [x] Verification criteria: Zero application code created before Phase 00 formal sign-off.

---

### Phase 01 – Backend Foundation and Authentication
- [x] FastAPI application starts successfully in Docker container with `/health` returning HTTP 200.
- [x] SQLAlchemy 2.x async engine connects to PostgreSQL 16; Alembic migrations execute cleanly up and down.
- [x] Multi-tenant schema enforces composite unique keys `UNIQUE (organization_id, id)` and composite foreign keys `FOREIGN KEY (organization_id, parent_id)`.
- [x] PostgreSQL Row-Level Security (RLS) policies configured on all tenant tables with safe transaction-scoped `SET LOCAL app.current_org_id = :org_id;` and connection check-in listener issuing `RESET ALL` and invalidating connections on reset failure.
- [x] User authentication endpoint `/api/v1/auth/login` verifies Argon2id password hashes and returns signed RS256/HS256 JWT tokens.
- [x] Token refresh endpoint rotates refresh tokens and invalidates the consumed credential; streaming ticket endpoint `/api/v1/auth/streaming-ticket` issues 60s scoped tickets for SSE connections.
- [x] RBAC dependency guards enforce permissions across `ADMIN`, `SRE_LEAD`, `OPERATOR`, and `VIEWER` roles.
- [x] Multi-tenant isolation verified: Cross-organization queries and mutations are blocked at both RLS and foreign-key constraint levels.
- [x] Redis 7 connection pool and Celery 5.x task routing verified across dedicated queues (`investigation_high`, `investigation_default`, `telemetry_ingest`, `remediation_exec`).
- [x] Test Requirements: $\ge 90\%$ test coverage on auth and database modules.

---

### Phase 02 – Sample E-Commerce Target Application
- [x] User, Product, Order and Payment microservices run in the isolated target Compose stack.
- [x] The synthetic generator supports seeded scenarios, configurable concurrency and rates of 10–50 requests per second.
- [x] Order checkout persists state across independent databases, retries idempotently, and compensates inventory after a confirmed payment decline or cancellation.
- [x] Authenticated development fault controls set bounded, expiring scenarios with observable failure symptoms.
- [x] Liveness and readiness distinguish healthy, degraded and unavailable states.
- [x] In-process and live integration tests verify baseline operations, fault behavior, concurrent checkout, lost payment responses, and recovery after restart.

---

### Phase 03 – Observability and Telemetry Stack
- [x] Authenticated Collector receivers accept OTLP logs, metrics, and traces from all four target services.
- [x] Prometheus scrapes the Collector every five seconds, and Grafana provisions dashboards for golden signals and saturation.
- [x] Loki stores structured logs with trace and span IDs. Tempo stores correlated checkout traces across Order, User, Product, and Payment.
- [x] OpsPilot authorizes bounded telemetry queries and records service and deployment metadata in PostgreSQL.
- [x] Live tests observe normal and faulted checkout telemetry, Collector recovery, producer authentication, redaction, and tenant isolation.

---

### Phase 04 – ML Anomaly Detection Engine
- [x] Extract numerical features from real Prometheus telemetry on 1-, 5-, and 15-minute boundaries and retain missing observations as unknown.
- [x] Evaluate static limits and statistics from prior windows, and produce explainable events with persistence, deduplication, and recovery.
- [x] Train and version Isolation Forest models on chronological data and corroborate model outliers with statistical evidence before opening an event on that basis.
- [x] Verify database migrations, tenant isolation, and scheduled event generation against the local stack.
- [x] Publish a reproducible benchmark with labelled scenarios, precision, recall, F1, confusion counts, delay, and inference latency. See the [anomaly detection guide](../anomaly-detection.md#reproduce-the-lab-benchmark).
- [ ] Verify a false-positive rate below 1% across a two-hour clean baseline before using the detector for production alerting.

---

### Phase 05 – Incident Management Core
- [x] Service registry endpoints create, update, list, and deactivate tenant-scoped services and dependencies.
- [x] An isolated PostgreSQL test groups 50 concurrent anomaly events with one earlier event into one incident and preserves one reference per anomaly.
- [x] Deterministic P1–P4 classification uses service criticality and measured error or business failure rate.
- [x] Incident transitions validate the canonical state sequence; direct `DETECTED` to `RESOLVED` returns HTTP 400.
- [x] Durable notification records are published to a tenant Redis Pub/Sub channel by a background worker.
- [x] Unit and live PostgreSQL tests cover grouping, idempotency, migration, and tenant isolation.
- [ ] Measure correlation precision and recall on a labelled corpus containing unrelated failures.

---

### Phase 06 – RAG Knowledge Base
- [x] Qdrant collection `opspilot_knowledge_base` initialized with single dense vector configuration (1536 dim, Cosine distance, matching `text-embedding-3-small`) in local SDK tests; live server verification pending.
- [x] Ingestion validates Markdown, TXT, JSON, YAML, and text PDF; tracks hashes, versions and indexing status in the catalog. PostgreSQL migration is compiled offline; live validation pending.
- [x] Mandatory metadata filters (`organization_id`, `service_name`, `doc_type`) restrict vector search candidate pools in local SDK tests; live server verification pending.
- [x] Hybrid dense/BM25 retrieval returns fused top-k chunks with source provenance; configurable reranking, thresholds, deduplication and context limits are tested offline.
- [ ] Dedicated sparse index and cross-encoder reranker remain scaling options; the current bounded BM25 scan and score boost are implemented.
- [x] Offline fixture recall test confirms simulated incident queries retrieve matching runbooks with $> 0.85$ top-3 recall and zero cross-tenant retrieval. Live relevance evaluation is pending.

---

### Phase 07 – LangGraph Multi-Agent Investigation Engine
- [x] LangGraph `StateGraph` initializes with strongly-typed `InvestigationState` and plain Redis 7 checkpoint persistence; live Redis verification pending.
- [x] Supervisor routes execution to Triage, which scopes the time window and first-level service dependency blast radius.
- [x] Log, Metric, and Trace Analysis execute in parallel via independent async branches in offline graph tests.
- [x] Explicit `sync_telemetry` barrier joins parallel telemetry branches before Deployment Analysis.
- [x] RCA synthesizes evidence, queries RAG, and outputs distinct Observed Facts, Correlations, Hypotheses, and epistemic status in offline tests.
- [x] Knowledge retrieval agent returns cited Phase 06 chunks and resolved incident references; verifier rejects unknown IDs and unsupported numeric observations in offline tests.
- [x] Authenticated API starts, lists, inspects and cancels runs, with durable evidence, findings, citations and usage fields. Live PostgreSQL/Celery/Redis validation remains pending.
- [x] Conditional retries are bounded to three cycles and timeouts produce an `INCONCLUSIVE` report.
- [x] Model output is validated against Pydantic schemas and cannot execute arbitrary code.
- [ ] Checkpoint pause & resume: Graph pauses at `interrupt_before=["execute_remediation"]` and reliably resumes via `app.ainvoke(None, config=config)` after human approval.
- [x] SSE emits sanitized agent activity, tool query scopes, and evidence summaries with allowlisted fields; private reasoning is suppressed in offline tests.
- [ ] Full automated investigation completes within 90 seconds.
- [ ] Test Requirements: End-to-end multi-agent test against mock observability fixtures evaluating RCA accuracy, schema adherence, and interruption/resumption mechanics.

---

### Phase 08 – Controlled Remediation and Recovery Verification
- [ ] Allowlisted Typed Action Registry rejects any action not explicitly defined (e.g., `RestartPodAction`, `RollbackDeploymentAction`).
- [ ] Zero arbitrary shell, bash, Python, or SQL code execution permitted.
- [ ] **100% Human-in-the-Loop (HITL) Policy:** All remediation actions strictly require explicit human operator approval in v1.0. Zero autonomous execution permitted.
- [ ] Cryptographic SHA-256 `plan_hash` binding generated: `SHA256(action_type + canonical_json(parameters))`.
- [ ] Approval endpoint validates operator RBAC (`SRE_LEAD` or `ADMIN`), 30-minute approval TTL, and checks `plan_hash` integrity; any modified parameters reject execution with HTTP 409 Conflict.
- [ ] Remediation execution runs inside an isolated ephemeral Docker container with dropped Linux capabilities (`CAP_DROP_ALL`), read-only root filesystem, and zero host filesystem mounts.
- [ ] Recovery Verification Agent evaluates fresh 5-minute telemetry (error rate $< 0.1\%$, P95 latency baseline, health probe HTTP 200).
- [ ] Verified recovery transitions incident to `RESOLVED`; failed recovery transitions incident to `ESCALATED`.
- [ ] All approval events, parameters, and container logs recorded in append-only PostgreSQL `audit_logs` table.
- [ ] Test Requirements: Sandbox privilege isolation security tests, approval token lifecycle tests, `plan_hash` tamper-rejection assertions, and post-remediation verification assertions.

---

### Phase 09 – React TypeScript Frontend Application
- [ ] Single-page application builds cleanly with Vite without TypeScript or CSS errors.
- [ ] All 12 operational views implemented and accessible via client-side routing.
- [ ] Overview Dashboard displays Golden Signals, active incident badges, and service health grid.
- [ ] Auditable AI Investigation Timeline displays live streaming agent events, tool inputs, and tool outputs via Server-Sent Events (SSE) using Bearer auth / streaming tickets, suppressing private CoT tokens.
- [ ] Root Cause Analysis view visually distinguishes Observed Facts, Correlations, Hypotheses, and Epistemic Status badges (`PROVISIONAL`, `VERIFIED`, `INCONCLUSIVE`).
- [ ] Remediation Center renders configuration diff previews, parameter breakdown, and modal for explicit human approval/rejection.
- [ ] Responsive UI supports desktop and laptop resolutions with accessible dark mode color contrast.
- [ ] Test Requirements: Vitest component unit tests; Playwright end-to-end tests covering login, incident navigation, and remediation approval.

---

### Phase 10 – Testing, Evaluation, Security Hardening and Deployment
- [ ] Complete automated test suite passes with $\ge 85\%$ code coverage across backend and frontend.
- [ ] Ingestion load test (Locust / k6) demonstrates sustained throughput of $\ge 5,000$ telemetry events/sec with P95 latency $< 100\text{ms}$.
- [ ] Security audit: Zero critical/high vulnerabilities in Trivy container scans; PII redactor verifies $100\%$ masking of test credit card and token patterns.
- [ ] Prompt injection defense benchmark confirms system ignores adversarial prompts embedded in log payloads.
- [ ] 8-Dimension Evaluation Benchmark Suite executed per `evaluation-strategy.md`, recording measured results against target thresholds.
- [ ] Resource-Aware Local Docker Compose profiles (`core` ~2.5GB RAM, `observability` ~2GB RAM, `target-app` ~1.5GB RAM) verified for incremental local development.
- [ ] AWS production deployment assets (ECS task definitions, Terraform/CloudFormation templates) validated.
- [ ] Comprehensive final demonstration script and documentation validated.
