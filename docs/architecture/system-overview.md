# OpsPilot – System Overview Architecture Document

**Document Version:** 1.1.0  
**Status:** Approved Architectural Blueprint (Phase 00 - Reviewed & Corrected)  
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-11-18  

---

## 1. Executive Summary & Vision

Modern cloud-native software architectures consist of deeply interconnected microservices, managed databases, distributed caches, and third-party APIs. When incidents occur in such distributed systems, engineering teams encounter severe operational friction:

- **Alert Fatigue & Signal Fragmentation:** High-volume alerts without unified correlation leave on-call engineers sifting through tens of thousands of log lines, metric spikes, and distributed trace spans across siloed dashboards (Grafana, Loki, Tempo, CloudWatch).
- **Cognitive Overload & Delayed MTTR:** Diagnosing non-trivial failure cascades (e.g., connection pool exhaustion caused by an unindexed query triggered after a deployment) requires deep domain knowledge and cross-service analysis under high stress, driving Mean Time to Resolution (MTTR) into hours.
- **Remediation Risk & Blind Automation:** Naive automation or hurried manual interventions often exacerbate outages through unverified commands, incorrect pod restarts, or unvalidated configuration rollbacks.

**OpsPilot** is an enterprise-grade, AI-powered platform for **automated incident investigation, root cause analysis (RCA), and controlled auto-remediation**. OpsPilot integrates continuous observability telemetry with hybrid machine learning anomaly detection, multi-agent LLM reasoning (orchestrated via LangGraph), retrieval-augmented operational knowledge (RAG), and a safe, human-supervised remediation sandbox.

The platform enforces a strict epistemic taxonomy:
1. **Observed Facts:** Verifiable, immutable data points extracted directly from logs, metrics, traces, and deployment manifests.
2. **Correlations:** Temporal and topological alignments observed across distinct service signals.
3. **Hypotheses:** Candidate explanations synthesized by reasoning agents, tagged with supporting and refuting evidence. These remain **provisional** until corroborated.
4. **Verified Root Causes:** Hypotheses corroborated by multi-signal concordance ($\ge 2$ independent sources) and validated against historical precedent. When evidence is insufficient, the system explicitly reports **Inconclusive Findings** and escalates to human operators.

---

## 2. High-Level System Modules

The OpsPilot platform is architected around eleven cohesive modules:

```
+----------------------------------------------------------------------------------------------------+
|                                         OPSPILOT PLATFORM                                          |
+----------------------------------------------------------------------------------------------------+
|  [Module 1] Sample E-Commerce Target App  -->  [Module 2] Observability & Telemetry (OTel/Prom/Loki)|
|                                                                 |                                  |
|                                                                 v                                  |
|  [Module 4] ML Anomaly Detection          <--  [Module 3] Ingestion, Normalization & PII Redaction |
|       |                                                                                            |
|       v                                                                                            |
|  [Module 5] Incident Management & Correlation                                                      |
|       |                                                                                            |
|       +---------------------------------------+------------------------------------+               |
|       |                                       |                                    |               |
|       v                                       v                                    v               |
|  [Module 6] RAG Knowledge Base          [Module 7] Multi-Agent Investigation   [Module 11] Frontend|
|  (Qdrant - Runbooks/Past Incidents)     (LangGraph Orchestration)              (React/TypeScript)  |
|       |                                       |                                    ^               |
|       +-------------------------------------->|                                    |               |
|                                               v                                    |               |
|                                         [Module 8] Root Cause Analysis Engine      |               |
|                                               |                                    |               |
|                                               v                                    |               |
|                                         [Module 9] Controlled Remediation Engine   |               |
|                                         (Allowlisted Sandbox + 100% HITL Gate)     |               |
|                                               |                                    |               |
|                                               v                                    |               |
|                                         [Module 10] Recovery Verification Engine --+               |
+----------------------------------------------------------------------------------------------------+
```

### Module 1: Sample E-Commerce Application (Target System)
A realistic, distributed multi-tier microservice workload serving as the observation target and failure-injection testbed:
- **User Service:** Authentication, profile management, JWT validation.
- **Product Catalog Service:** Search, inventory lookup, cached read queries.
- **Order Service:** Durable checkout workflow across independent databases, with retry and inventory compensation.
- **Payment Service:** Third-party gateway simulation, circuit breaker, retry queues.
- **Shared Infrastructure:** PostgreSQL relational database, Redis cache. (RabbitMQ is excluded from the initial implementation to minimize operational footprint).
- **Fault Injection Harness:** Authenticated, expiring development scenarios for bounded CPU and memory pressure, simulated timeouts and configuration regressions. See the [Phase 02 target guide](../phase-02-target-app.md).

### Module 2: Observability and Telemetry Stack
Unified telemetry extraction layer adhering to OpenTelemetry standards:
- **Structured Application Logs:** JSON-formatted logs with embedded `trace_id`, `span_id`, `service_name`, and severity level shipped to Grafana Loki.
- **Golden Signal Metrics:** Request rate, error rate, P50/P95/P99 latency, CPU, memory, and database pool utilization scraped by Prometheus.
- **Distributed Traces:** OpenTelemetry SDK instrumentation propagating W3C Trace Context across HTTP boundaries, stored in Grafana Tempo.
- **Deployment Events:** Tenant-scoped startup events imported from Loki into PostgreSQL through Celery. See the [Phase 03 observability guide](../phase-03-observability.md).

### Module 3: Data Ingestion and Normalization Pipeline
High-throughput ingestion layer decoupling raw telemetry from internal processing:
- **Timestamp Harmonization:** Uniform conversion to ISO 8601 UTC with microsecond precision.
- **Entity Resolution:** Mapping incoming events to registered Services, Environments, and Organizations.
- **Trace-Log-Metric Correlation:** Indexing telemetry records by unified `trace_id` and service identifiers.
- **PII Redaction & Sanitization:** Regex- and NER-based maskers stripping credit cards, emails, tokens, and IP addresses before downstream storage or LLM ingestion.
- **Decoupled Asynchronous Processing:** Redis streams and lists buffer incoming telemetry batches; Celery queue workers consume and process batches asynchronously.

### Module 4: Machine Learning Anomaly Detection
Multi-layered detector avoiding single-point ML failure:
- **Rule-Based Thresholds:** Deterministic triggers for hard statutory limits (e.g., HTTP 5xx rate > 5%, disk space < 10%).
- **Statistical Z-Score / IQR Detectors:** Dynamic baselines accounting for rolling mean and variance, detecting step shifts.
- **Isolation Forest Unsupervised Detection:** Multivariate feature vector analysis (latency, concurrency, error rates, CPU/memory) detecting complex multi-metric anomalies without labeled training data.
- **Calibrated Scoring Policy:** Isolation Forest raw anomaly scores are normalized through min-max scaling; they are explicitly treated as *uncalibrated anomaly rank indicators* rather than posterior probabilities. Incidents require multi-signal corroboration.

### Module 5: Incident Management & Lifecycle
Authoritative state machine orchestrating operational responses:
- **Deduplication & Windowing:** Aggregation of burst alerts into a single cohesive incident based on service topology and temporal proximity (5-minute sliding window).
- **Severity Classification:** P1 (Critical - Customer Impacting), P2 (Major - Degraded Performance), P3 (Moderate - Non-Critical Subsystem), P4 (Minor - Informational).
- **State Machine Transitions:** `DETECTED` -> `INVESTIGATING` -> `DIAGNOSED` -> `REMEDIATION_PENDING` -> `REMEDIATING` -> `VERIFYING` -> `RESOLVED` (or `ESCALATED` / `CLOSED`).
- **Notification Broker:** Real-time dispatching to Redis Pub/Sub for frontend Server-Sent Events (SSE) streaming.

### Module 6: RAG Knowledge Base (Retrieval-Augmented Generation)
Specialized technical context retrieval system decoupled from real-time telemetry:
- **Corpus Ingestion:** Parsing markdown operational runbooks, post-mortem post-incident reviews (PIR), service architecture diagrams, API schemas, and rollback procedures.
- **Initial Embedding Configuration:** Single standardized model: **OpenAI `text-embedding-3-small` (1536 dimensions)**. Qdrant vector collections are configured strictly for 1536 dimensions.
- **Chunking & Indexing:** Semantic header-based chunking (512–1024 tokens with 15% overlap) stored in Qdrant with dense vectors and metadata payload indices (`organization_id`, `service_name`, `doc_type`).
- **Initial Retrieval Pipeline:** Strict metadata pre-filtering by `organization_id` (mandatory tenant isolation) and `service_name`, followed by dense vector cosine similarity search. (Hybrid BM25 search and cross-encoder reranking are architected as optional Phase 06 enhancements).

### Module 7: Multi-Agent Investigation (LangGraph)
Cooperative graph of specialized reasoning agents:
1. **Supervisor Agent:** Orchestrates graph routing, delegates investigative branches, tracks investigation plan.
2. **Triage Agent:** Analyzes incident metadata, scopes affected blast radius, prioritizes signals.
3. **Parallel Telemetry Fan-Out:**
   - **Log Analysis Agent:** Queries Loki for exception stack traces, frequency changes, error cascades.
   - **Metrics Analysis Agent:** Queries Prometheus for anomaly confirmation, metric inflection points, saturation indicators.
   - **Trace Analysis Agent:** Queries Tempo for high-latency spans, downstream bottleneck identification, error propagation graphs.
4. **Synchronization Barrier:** Joins all three telemetry branches before advancing.
5. **Deployment Analysis Agent:** Correlates incident timeline against recent CI/CD deployments, flag changes, config updates.
6. **Root Cause Analysis (RCA) Agent:** Synthesizes multi-agent outputs, evaluates hypotheses, determines verified root cause or marks inconclusive.
7. **Remediation Recommendation Agent:** Queries runbooks, selects allowlisted action templates, constructs parameterized remediation plan.
8. **Verification Agent:** Queries post-remediation telemetry against baselines to validate full service recovery.

### Module 8: Root Cause Analysis Engine
Structured synthesis engine:
- Aggregates findings from Log, Metric, Trace, and Deployment agents.
- Formulates competitive hypotheses ($H_1, H_2, \dots$).
- Evaluates corroborating evidence and contradiction flags for each hypothesis.
- Requires $\ge 2$ independent telemetry signals to promote a hypothesis to `VERIFIED_ROOT_CAUSE`. If corroboration is missing, report is tagged `PROVISIONAL` or `INCONCLUSIVE`.
- Produces an explainable investigation report without exposing private chain-of-thought tokens.

### Module 9: Controlled Remediation Engine
Strictly governed execution engine enforcing enterprise safety:
- **100% Human-in-the-Loop Policy:** In the initial version, **ALL remediation actions require explicit human operator approval**. No autonomous production execution is permitted.
- **No Arbitrary Execution:** Zero LLM code generation, bash execution, raw Python, or arbitrary SQL execution.
- **Allowlisted Action Registry:** Fixed, typed actions (`RestartPodAction`, `RollbackDeploymentAction`, `ScaleReplicasAction`, `FlushRedisCacheAction`).
- **Cryptographic Plan Integrity:** Approvals are cryptographically bound to the SHA-256 hash of the exact plan parameters. Any parameter change invalidates the approval.
- **Sandboxed Execution:** Action execution restricted inside a dedicated ephemeral local Docker runner container with dropped Linux capabilities (`CAP_DROP_ALL`), read-only root filesystem, zero host volume mounts, and 120-second timeout.
- **Immutable Audit Trail:** Append-only PostgreSQL audit log records capturing actor identity, action type, parameter hash, and before/after diffs.

### Module 10: Recovery Verification Engine
Automated deterministic post-remediation health validation:
- Evaluates fresh telemetry windows (3–5 minutes) post-remediation against pre-incident baseline metrics.
- Checks: Error rate returned to $< 0.1\%$, P95 latency back within SLA thresholds, zero fatal crash loops, healthcheck endpoints returning HTTP 200.
- Automatic escalation and incident reopening if verification criteria fail.

### Module 11: Frontend Dashboard (React + TypeScript)
Single-pane-of-glass operator console:
- Incident command center with real-time SSE investigation streaming.
- Auditable investigation timeline visualizing agent activity, tool calls, sanitized inputs/outputs, evidence discovered, and timestamps (private chain-of-thought tokens are suppressed).
- Remediation approval modal with diff previews, parameter inspection, and cryptographic token submission.

---

## 3. Non-Functional Requirements (NFRs)

| Dimension | Specification | Architecture Realization |
| :--- | :--- | :--- |
| **Availability** | 99.9% uptime for core API and ingestion | Modular monolith deployed across redundant ECS/EKS tasks; stateless API nodes. |
| **Telemetry Ingestion Throughput** | $\ge 5,000$ telemetry events/sec per cluster | Ingestion via async FastAPI endpoints pushing directly to Redis streams; background Celery workers. |
| **Investigation Latency** | Full multi-agent RCA complete within 90 seconds | Parallel sub-agent execution via LangGraph branches (Log, Metric, Trace run concurrently). |
| **Security & Privacy** | Zero PII leakage to LLM providers; Zero unauthenticated executions | Regex/NER sanitization layer; JWT + RBAC; typed allowlisted remediation actions; 100% HITL gates. |
| **Auditability & Compliance** | 100% immutable history of incident actions | Append-only PostgreSQL audit log tables storing user identity, parameter hashes, timestamps, and diffs. |
| **Local Resource Footprint** | $< 3\text{ GB}$ RAM for core development profile | Docker Compose profiles (`core`, `observability`, `target-app`) enable incremental component activation. |

---

## 4. Phase 00 Status & Architecture Boundaries

- **Planned Components:** All modules, data models, agent graphs, APIs, and sandbox specifications described herein represent target designs to be implemented iteratively across Phases 01 through 10.
- **Implemented Scope in Phase 00:** Architecture definitions, component designs, data schemas, API contracts, risk registers, and system diagrams. No production backend or frontend application code is implemented until Phase 00 receives formal sign-off.
