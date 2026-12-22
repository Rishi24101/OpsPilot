# OpsPilot – Phase 00 Architecture Review & Correction Report

**Document Version:** 1.0.0  
**Status:** Approved Review & Correction Report  
**Author:** OpsPilot Engineering Architecture Team  
**Date:** 2026-11-18  

---

## 1. Executive Summary

Following the initial generation of the Phase 00 Architecture Blueprint, a comprehensive technical audit was conducted across all ten architecture specifications, planning documents, and system diagrams. The audit identified eleven areas requiring architectural refinement, consistency alignment, and security hardening.

This report documents the exact deficiencies identified and the corrective architectural enhancements implemented across the repository. **All corrections have been made strictly at the architecture, specification, and diagram level without introducing premature application code.**

---

## 2. Granular Breakdown of Architectural Corrections

### Focus Area 1: LangGraph Multi-Agent Workflow
- **Deficiency Identified:** The initial description of parallel execution lacked an explicit barrier synchronization node; the Python code example in `agentic-workflow.md` did not perfectly mirror the diagram; checkpoint resumption after human approval lacked implementation details.
- **Corrections Implemented:**
  1. Standardized an explicit **parallel fan-out / barrier fan-in** topology: Triage fans out to `log_analysis`, `metric_analysis`, and `trace_analysis`, which join at an explicit `sync_telemetry` barrier node before passing to `deployment_analysis`.
  2. Implemented `route_after_rca` conditional routing supporting iterative scope refinement (up to 3 iterations) or escalation if inconclusive.
  3. Aligned the Python LangGraph code definition to match the written architecture and Mermaid diagram 100%.
  4. Documented explicit checkpoint persistence via `RedisSaver` (keyed by `thread_id = "incident_" + incident_id`) and detailed how the API resumes execution via `ainvoke(None)` upon operator sign-off.

---

### Focus Area 2 & 5: Human Approval Lifecycle & Remediation Policy
- **Deficiency Identified:** Ambiguity existed regarding whether low-risk actions could run autonomously; parameter tampering between approval and execution was not mathematically prevented.
- **Corrections Implemented:**
  1. Enforced a **Strict 100% Human-in-the-Loop (HITL) Policy**: In Version 1.0, **ALL remediation actions require explicit human operator approval**. Autonomous production execution is prohibited.
  2. Implemented **Plan Integrity Hashing**: The backend generates a deterministic SHA-256 `plan_hash` of the normalized action type and parameters. Approvals are cryptographically bound to this hash. If parameters are altered, the approval token is invalidated with HTTP 409 Conflict.
  3. Formally documented the end-to-end 9-step approval lifecycle: Plan generation $\rightarrow$ Persistence $\rightarrow$ Graph pause $\rightarrow$ Operator identity/RBAC check $\rightarrow$ Expiry/Hash validation $\rightarrow$ Checkpoint resumption $\rightarrow$ Sandbox execution $\rightarrow$ Fresh telemetry verification $\rightarrow$ Append-only audit record.

---

### Focus Area 3: RAG Configuration & Model Standardization
- **Deficiency Identified:** Multiple embedding models with conflicting vector dimensions were referenced; Qdrant vector sizing was not unified; hybrid search and reranking added excessive Day-1 complexity.
- **Corrections Implemented:**
  1. Standardized on a **single embedding model**: **OpenAI `text-embedding-3-small` (1536 dimensions)**.
  2. Configured the Qdrant `opspilot_knowledge_base` collection strictly for **1536 dimensions** with Cosine distance.
  3. Documented a simple, robust initial dense retrieval pipeline with mandatory `organization_id` tenant pre-filtering and source attribution tags (`doc_id`, `source_file`, `section_header`).
  4. Explicitly categorized hybrid BM25 search and cross-encoder reranking as **optional Phase 06 enhancements**.

---

### Focus Area 4: Database Integrity & Cross-Tenant Reference Prevention
- **Deficiency Identified:** Standard single-column foreign keys (`service_id REFERENCES services(id)`) could permit cross-tenant data references if application validation failed; connection poolers could bleed PostgreSQL RLS session variables across requests.
- **Corrections Implemented:**
  1. Enforced **Composite Foreign Keys** `(organization_id, target_id)` across all parent-child relationships, backed by composite unique constraints `UNIQUE (organization_id, id)`.
  2. Defined safe PostgreSQL RLS connection-pool management: RLS context is set strictly using **`SET LOCAL app.current_org_id = :org_id;` inside explicit transaction blocks**, which automatically clears upon commit or rollback.
  3. Clarified entity cardinality: Incidents (1) $\rightarrow$ (N) Investigation Runs $\rightarrow$ (N) Findings & Evidence; Incidents (1) $\rightarrow$ (0..1) Root Cause Reports; Remediation Plans (1) $\rightarrow$ (1) Approval Requests $\rightarrow$ (0..1) Executions $\rightarrow$ (1) Verification Results.

---

### Focus Area 6: Epistemic Rigor & Root Cause Classification
- **Deficiency Identified:** Synthesized RCA reports risked being prematurely labeled as "verified" without objective multi-signal corroboration.
- **Corrections Implemented:**
  1. Enforced that RCA reports are initialized as `PROVISIONAL` or `INCONCLUSIVE`, never auto-labeled `VERIFIED`.
  2. Established a mathematical threshold for verification: Corroboration by $\ge 2$ independent telemetry sources (e.g. Log + Metric) and zero unrefuted counter-evidence.
  3. Explicitly allowed **Inconclusive Findings** and automated human escalation when evidence is contradictory or insufficient.

---

### Focus Area 7: Technology Stack Consistency
- **Deficiency Identified:** Conflicting mentions of RabbitMQ vs. Redis; ambiguous telemetry buffering responsibilities; multiple password hashing algorithms referenced.
- **Corrections Implemented:**
  1. Standardized on **Redis 7 and Celery 5.x** exclusively; completely removed RabbitMQ from the initial architecture.
  2. Defined telemetry buffering: Ingestion endpoints push batches to Redis Streams (`telemetry_stream`), and Celery workers consume batches asynchronously across dedicated queues (`telemetry_queue`, `anomaly_queue`, `investigation_queue`, `remediation_queue`).
  3. Standardized exclusively on **Argon2id** for user password hashing.
  4. Standardized on **Server-Sent Events (SSE)** for real-time investigation updates.

---

### Focus Area 8: Frontend Auditable Transparency
- **Deficiency Identified:** Previous documentation mentioned exposing raw reasoning tokens or private chain-of-thought, posing IP and security hazards.
- **Corrections Implemented:**
  1. Replaced private reasoning-token streaming with an **Auditable Investigation Timeline** displaying sanitized agent activity, tool calls, sanitized inputs/outputs, discovered evidence items, and concise operational explanations.
  2. Private internal LLM reasoning tokens and chain-of-thought are completely suppressed.

---

### Focus Area 9: API Transport Security & Streaming Tickets
- **Deficiency Identified:** Standard browser `EventSource` lacks support for custom `Authorization` headers.
- **Corrections Implemented:**
  1. Established **`Authorization: Bearer <token>`** as the primary SSE transport using `@microsoft/fetch-event-source`.
  2. Implemented a fallback mechanism via `POST /api/v1/auth/streaming-ticket`, generating short-lived (60-second), single-use tickets passed via query parameter `?ticket=<ticket>` for native browser clients.

---

### Focus Area 10: System Evaluation Framework
- **Deficiency Identified:** The architecture lacked measurable quality benchmarks and validation methodologies.
- **Corrections Implemented:**
  1. Authored a dedicated evaluation specification: [docs/planning/evaluation-strategy.md](../planning/evaluation-strategy.md).
  2. Defined target benchmarks across 8 dimensions (ML anomaly detection, incident correlation, RAG retrieval, agent findings, RCA accuracy, remediation safety, recovery verification, platform reliability).
  3. Clearly distinguished **Target Benchmark Metrics** from **Measured Implementation Results**.

---

### Focus Area 11: Resource-Aware Local Deployment Profiles
- **Deficiency Identified:** Running the complete system, observability stack, and sample e-commerce microservices locally would require 8+ GB RAM, hindering local development.
- **Corrections Implemented:**
  1. Architected three independent Docker Compose profiles in `deployment-architecture.md`:
     - `--profile core`: FastAPI, Celery, Postgres, Redis, Qdrant, React UI (~2.5 GB RAM).
     - `--profile observability`: OTel Collector, Prometheus, Loki, Tempo, Grafana (~2.0 GB RAM).
     - `--profile target-app`: Sample microservices & DB (~1.5 GB RAM).
  2. Developers can run `docker compose --profile core up -d` without needing local observability containers or AWS cloud infrastructure.

---

## 3. Deliverables Status Summary

| Document / Asset | Version | Status |
| :--- | :---: | :---: |
| [docs/architecture/system-overview.md](system-overview.md) | 1.1.0 | **Updated & Verified** |
| [docs/architecture/backend-architecture.md](backend-architecture.md) | 1.1.0 | **Updated & Verified** |
| [docs/architecture/database-design.md](database-design.md) | 1.1.0 | **Updated & Verified** |
| [docs/architecture/api-design.md](api-design.md) | 1.1.0 | **Updated & Verified** |
| [docs/architecture/agentic-workflow.md](agentic-workflow.md) | 1.1.0 | **Updated & Verified** |
| [docs/architecture/rag-architecture.md](rag-architecture.md) | 1.1.0 | **Updated & Verified** |
| [docs/architecture/security-design.md](security-design.md) | 1.1.0 | **Updated & Verified** |
| [docs/architecture/deployment-architecture.md](deployment-architecture.md) | 1.1.0 | **Updated & Verified** |
| [docs/architecture/frontend-architecture.md](frontend-architecture.md) | 1.1.0 | **Updated & Verified** |
| [docs/architecture/technology-decisions.md](technology-decisions.md) | 1.1.0 | **Updated & Verified** |
| [docs/planning/evaluation-strategy.md](../planning/evaluation-strategy.md) | 1.0.0 | **Created & Verified** |
| [docs/architecture/phase-00-review-report.md](phase-00-review-report.md) | 1.0.0 | **Created & Verified** |
| All 9 Mermaid Diagrams (`docs/diagrams/source/*.mmd`) | 1.1.0 | **Updated & Verified** |
| All 9 Rendered SVGs (`docs/diagrams/rendered/*.svg`) | 1.1.0 | **Regenerated & Verified** |
