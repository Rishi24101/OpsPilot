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
- [ ] OpenTelemetry Collector receives OTLP traces and metrics from all e-commerce microservices.
- [ ] Prometheus scrapes metrics from target services and OTel collector every 5 seconds.
- [ ] Grafana Loki ingests structured JSON application logs with correlated `trace_id` and `span_id`.
- [ ] Grafana Tempo ingests distributed trace spans, rendering complete multi-hop call graphs (User $\rightarrow$ Order $\rightarrow$ Payment $\rightarrow$ DB).
- [ ] Golden Signal PromQL queries (Error rate, P95 latency, request rate, DB connections) return live metrics.
- [ ] Test Requirements: Automated test asserts that generating a synthetic HTTP 500 error in Order Service produces an alert metric in Prometheus, a trace in Tempo, and an error log in Loki with identical `trace_id`.

---

### Phase 04 – ML Anomaly Detection Engine
- [ ] Telemetry ingestion endpoint processes incoming metric batches and strips all PII (credit cards, emails, IP addresses) via regex and NER.
- [ ] Rolling feature extraction worker computes mean, variance, and Z-scores over 1-minute and 5-minute sliding windows.
- [ ] Isolation Forest model infers anomaly rank scores on multivariate feature vectors within $< 50\text{ms}$ per evaluation.
- [ ] Anomaly Scoring Policy enforced: Isolation Forest scores are normalized as rank indicators and must be corroborated by statistical or rule thresholds before alerting.
- [ ] Injected database connection leak triggers an anomaly alert within 60 seconds of onset.
- [ ] False positive rate verified at $< 1\%$ across a 2-hour clean baseline traffic run.
- [ ] Test Requirements: Benchmark suite validating precision, recall, and F1-score against synthetic telemetry anomaly datasets.

---

### Phase 05 – Incident Management Core
- [ ] Service Registry endpoints allow registering, updating, and querying microservice topology.
- [ ] Incident deduplication engine successfully groups a burst of 50 metric/log alerts within a 5-minute window into a single cohesive incident record.
- [ ] Incident severity scoring correctly assigns P1 (Critical), P2 (Major), P3 (Moderate), or P4 (Minor) based on affected service tier and blast radius.
- [ ] Incident state machine strictly enforces valid transitions; illegal transitions (e.g., `DETECTED` $\rightarrow$ `RESOLVED` directly) return HTTP 400.
- [ ] Real-time incident events broadcast to Redis Pub/Sub channels for frontend streaming.
- [ ] Test Requirements: Comprehensive state machine transition tests and concurrent deduplication stress tests.

---

### Phase 06 – RAG Knowledge Base
- [ ] Qdrant collection `opspilot_knowledge_base` initialized with single dense vector configuration (1536 dim, Cosine distance, matching `text-embedding-3-small`).
- [ ] Ingestion pipeline parses operational runbooks, post-mortems, and rollback SOPs using Markdown header chunking.
- [ ] Mandatory metadata filters (`organization_id`, `service_name`, `doc_type`) properly restrict vector search candidate pools for strict tenant isolation.
- [ ] Simple dense cosine retrieval pipeline returns top-k matching chunks with complete source provenance attribution (`document_id`, `chunk_id`, `file_path`, `header_path`, `similarity_score`).
- [ ] Cross-encoder reranking and sparse BM25 hybrid search retained as optional future scope.
- [ ] Test Requirements: Retrieval recall testing confirming that simulated incident symptom queries retrieve corresponding runbooks with $> 0.85$ top-3 recall and verify zero cross-tenant retrieval.

---

### Phase 07 – LangGraph Multi-Agent Investigation Engine
- [ ] LangGraph `StateGraph` initializes with strongly-typed `InvestigationState` and `RedisSaver` checkpointer persistence.
- [ ] Supervisor Agent routes execution to Triage Agent, which scopes time window and blast radius.
- [ ] Log Analysis, Metric Analysis, and Trace Analysis Agents execute **in parallel** via independent async branches.
- [ ] Explicit synchronization barrier node `sync_telemetry` joins parallel telemetry branches before routing to Deployment Analysis.
- [ ] Root Cause Analysis (RCA) Agent synthesizes evidence, queries RAG knowledge base, and outputs distinct Observed Facts, Correlations, Hypotheses, and Epistemic Status (`PROVISIONAL`, `VERIFIED`, `INCONCLUSIVE`).
- [ ] Conditional routing and retry policy: Iteration count bounded to $\le 3$; transitions to `INCONCLUSIVE` / `ESCALATED` upon timeout or missing evidence.
- [ ] Zero arbitrary code execution: Agent prompts strictly produce validated Pydantic JSON schemas.
- [ ] Checkpoint pause & resume: Graph pauses at `interrupt_before=["execute_remediation"]` and reliably resumes via `app.ainvoke(None, config=config)` after human approval.
- [ ] Server-Sent Events (SSE) stream emits sanitized auditable timeline events (agent activity, tool calls, inputs, outputs, evidence, explanations); private LLM chain-of-thought tokens are strictly suppressed.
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
