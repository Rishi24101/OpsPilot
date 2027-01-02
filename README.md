# OpsPilot

> **AI-Powered Software Incident Investigation, Root Cause Analysis (RCA), and Controlled Auto-Remediation Platform**

[![Status: Phase 00 Reviewed & Corrected](https://img.shields.io/badge/Status-Phase%2000%20Approved-38bdf8?style=for-the-badge)](docs/architecture/phase-00-review-report.md)
[![Architecture: Modular Monolith](https://img.shields.io/badge/Architecture-Modular%20Monolith-34d399?style=for-the-badge)](docs/architecture/backend-architecture.md)
[![Agentic AI: LangGraph](https://img.shields.io/badge/Agentic%20AI-LangGraph-a78bfa?style=for-the-badge)](docs/architecture/agentic-workflow.md)
[![Vector DB: Qdrant 1536d](https://img.shields.io/badge/Vector%20DB-Qdrant%201536d-f59e0b?style=for-the-badge)](docs/architecture/rag-architecture.md)
[![Remediation: 100% HITL](https://img.shields.io/badge/Remediation-100%25%20HITL%20Safe-rose?style=for-the-badge)](docs/architecture/security-design.md)

---

## No-Docker quick start

Phase 11 adds a no-network [evaluation suite](docs/evaluation/README.md) with versioned synthetic incident cases, per-case CSV output and aggregate JSON. The suite compares semantic, BM25 and hybrid retrieval; a log-only baseline with the LangGraph workflow; statistical and Isolation Forest anomaly detection; and simulated remediation safety. The results are mock/local measurements, with live provider and infrastructure checks explicitly deferred.

The standalone demo runs the existing FastAPI backend and React frontend on Windows. It does not start Docker, PostgreSQL, Redis, Qdrant, Celery, or the sample commerce containers. Synthetic telemetry, knowledge and incidents live only in backend process memory.

```powershell
cd D:\OpsPilot
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Start-Demo.ps1
```

Open the UI at **http://127.0.0.1:5173** and API documentation at **http://127.0.0.1:8000/api/v1/docs**. The script uses an existing complete `.venv` on D, keeps temporary files and npm cache under `D:\OpsPilot\tmp`, and stops its backend process when the frontend exits. It does not install packages. If dependencies are absent, see [standalone setup](docs/standalone-demo.md) for safe installation commands and separate-terminal options.

1. Sign in with any nonempty email and password, keeping the **SRE Lead** preview role. Open **Failure scenarios** and inject one of eight fictional failures.
2. Open the created incident, inspect logs and metrics in Observability, then **Start investigation**. Review cited evidence and the provisional RCA.
3. In Remediation, **Propose plan** and **Request approval**. Sign out, sign in as **Admin**, approve the plan with its hash and typed service confirmation, then execute the allowlisted simulated action.
4. Inspect recovery verification, the resolved incident, audit history and downloadable report. The same user cannot approve their own proposal.

```mermaid
flowchart LR
  F[Scenario injection] --> T[Correlated telemetry]
  T --> A[Anomaly event]
  A --> I[Incident]
  I --> V[Evidence and knowledge retrieval]
  V --> R[Ranked RCA]
  R --> P[Allowlisted plan]
  P --> H[Human approval]
  H --> X[Simulated execution]
  X --> C[Recovery check and report]
```

| Runtime | Storage and providers | Required configuration |
| --- | --- | --- |
| `demo` | Process-local incidents, telemetry, documents, deterministic investigation, simulated remediation | `APP_ENV=demo`; scripts set frontend `VITE_DATA_MODE=backend-demo` |
| `development` | Configured PostgreSQL/Redis/Qdrant/observability; OpenAI only when configured | `DATABASE_URL`, `JWT_SECRET_KEY`; configure each integration used |
| `production` | Real configured services; no mock fallback | `DATABASE_URL`, `JWT_SECRET_KEY`, `OPENAI_API_KEY`, `TELEMETRY_ORGANIZATION_ID`, explicit `REDIS_URL` and `QDRANT_URL` |

The older browser-only fixture mode remains available with `VITE_DATA_MODE=demo`; it does not call the backend. `backend-demo` uses actual HTTP API workflows and displays the Demo Mode label. Restarting the backend clears all demo sessions, incidents, plans and uploaded documents. Simulation verifies fresh in-memory signals, not real infrastructure recovery. Live infrastructure integration remains unverified without those services.

---

## 1. Executive Summary & Vision

Modern cloud microservice architectures generate hundreds of thousands of logs, metrics, and distributed traces during operational outages. On-call Site Reliability Engineers (SREs) face alert fatigue, siloed telemetry tools, and high cognitive load, driving Mean Time to Resolution (MTTR) into hours and increasing the risk of rushed, destructive manual fixes.

**OpsPilot** is an enterprise-grade, autonomous incident investigation and controlled auto-remediation platform. It bridges the gap between raw distributed systems telemetry and autonomous mitigation through:
1. **Continuous Telemetry Monitoring:** Ingesting OpenTelemetry metrics, structured Loki logs, Tempo distributed traces, and deployment markers.
2. **Hybrid Anomaly Detection:** Combining rule-based thresholds, statistical rolling baselines (Z-Score & IQR), and unsupervised Isolation Forest models with uncalibrated anomaly ranking scores.
3. **Automated Incident Lifecycle:** Deduplicating alert storms within 5-minute sliding windows, scoring severity (P1–P4), and maintaining deterministic PostgreSQL state machines.
4. **LangGraph Multi-Agent Investigation:** Orchestrating specialized agents (Supervisor, Triage, Log, Metric, Trace, Barrier Sync, Deployment, RCA, Remediation, and Verification) executing with parallel fan-out and barrier synchronization.
5. **RAG-Grounded Operational Knowledge:** Decoupling real-time telemetry from operational runbooks, post-mortems, and rollback SOPs indexed in Qdrant with dense 1536-dimensional vectors (`text-embedding-3-small`) and strict `organization_id` tenant pre-filtering.
6. **Strict Epistemic Classification:** Systematically categorizing findings into **Observed Facts**, **Correlations**, **Hypotheses** (provisional), and **Verified Root Causes** ($\ge 2$ independent corroborated signals), with explicit support for **Inconclusive Findings** and human escalation.
7. **100% Human-in-the-Loop Controlled Remediation:** In Version 1.0, **ALL remediation actions require explicit human operator approval**. Actions use strictly typed allowlists (`RestartPodAction`, `RollbackDeploymentAction`, `ScaleReplicasAction`), zero arbitrary shell execution, cryptographic plan parameter hash binding (SHA-256), and execution in ephemeral, capability-dropped local Docker sandboxes.
8. **Deterministic Recovery Verification:** Probing fresh Golden Signals against pre-incident baselines over a 5-minute window to mathematically confirm full service recovery before resolving incidents.

---

## 2. High-Level Architecture Overview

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

---

## 3. Technology Stack

| Layer | Primary Technologies | Rationale |
| :--- | :--- | :--- |
| **Backend API** | Python 3.11+, FastAPI, Pydantic v2 | High-throughput asynchronous I/O, native ML/AI integration, strict schema validation. |
| **Persistence & Cache** | PostgreSQL 16 (SQLAlchemy 2.x, asyncpg), Redis 7 | Composite tenant keys, ACID consistency, Redis stream buffers, Celery broker, and RedisSaver checkpointer. |
| **Background Processing** | Celery 5.x | Dedicated queues for telemetry ingestion, anomaly detection, high-priority and default investigations, and remediation. |
| **Frontend Console** | React 18, TypeScript, Vite, Tailwind CSS, TanStack Query | Single-Page Application (SPA) with auditable SSE agent streaming and Recharts visualization. |
| **Machine Learning** | Scikit-learn (Isolation Forest), NumPy, Pandas | Unsupervised multivariate anomaly detection with uncalibrated anomaly ranking scores. |
| **Agentic AI** | LangGraph, LangChain Core | Explicit state graph, parallel fan-out, barrier synchronization, and `interrupt_before` HITL gates. |
| **RAG Knowledge Base** | Qdrant, text-embedding-3-small (1536 dim) | Dense vector search, mandatory `organization_id` tenant pre-filtering, exact source provenance. |
| **Observability Stack** | OpenTelemetry, Prometheus, Grafana Loki, Grafana Tempo | Open-standard telemetry pipeline correlating logs, metrics, and traces via W3C Trace Context. |
| **Local Infrastructure** | Docker Compose Profiles (`core`, `observability`, `target-app`) | Resource-aware local development ($< 3\text{ GB}$ RAM for core profile) without AWS prerequisites. |

---

## 4. Architectural Documentation Map

All technical specifications, contracts, and design models are documented in `docs/`:

### 4.1 Architecture Specifications (`docs/architecture/`)
- [system-overview.md](docs/architecture/system-overview.md): System vision, 11 core modules, non-functional requirements (NFRs), and boundaries.
- [backend-architecture.md](docs/architecture/backend-architecture.md): FastAPI modular monolith design, Celery queues, Redis streams, safe RLS context management.
- [frontend-architecture.md](docs/architecture/frontend-architecture.md): React 18 TypeScript SPA, 12 SRE views, auditable timeline (no private CoT), header-based SSE.
- [agentic-workflow.md](docs/architecture/agentic-workflow.md): LangGraph multi-agent graph, parallel fan-out/fan-in, barrier sync, Redis checkpointer resumption.
- [rag-architecture.md](docs/architecture/rag-architecture.md): Qdrant dense vector storage (1536 dim), semantic header chunking, tenant isolation, source attribution.
- [database-design.md](docs/architecture/database-design.md): PostgreSQL 16 schema, composite tenant foreign keys `(org_id, parent_id)`, plan hash binding, safe RLS.
- [api-design.md](docs/architecture/api-design.md): REST API specification (`/api/v1/`), streaming tickets, plan hash validation, RFC 7807 problem details.
- [security-design.md](docs/architecture/security-design.md): Argon2id hashing, RBAC matrix, PII redaction, prompt injection defense, sandbox isolation.
- [technology-decisions.md](docs/architecture/technology-decisions.md): Architecture Decision Records (ADRs 001–011) covering key design choices and trade-offs.
- [deployment-architecture.md](docs/architecture/deployment-architecture.md): Resource-aware Docker Compose profiles vs. Production AWS Multi-AZ cloud architecture.
- [phase-00-review-report.md](docs/architecture/phase-00-review-report.md): Formal review and correction report detailing all Phase 00 architectural enhancements.

### 4.2 Diagrams (`docs/diagrams/`)
Both source Mermaid (`.mmd`) and rendered vector SVG (`.svg`) files are versioned in the repository:

| # | Diagram Title | Source (.mmd) | Rendered Vector (.svg) |
| :-: | :--- | :--- | :--- |
| **01** | High-Level System Architecture | [Source](docs/diagrams/source/01-high-level-system-architecture.mmd) | [Rendered SVG](docs/diagrams/rendered/01-high-level-system-architecture.svg) |
| **02** | End-to-End Incident Data Flow | [Source](docs/diagrams/source/02-end-to-end-data-flow.mmd) | [Rendered SVG](docs/diagrams/rendered/02-end-to-end-data-flow.svg) |
| **03** | Incident Lifecycle State Machine | [Source](docs/diagrams/source/03-incident-lifecycle.mmd) | [Rendered SVG](docs/diagrams/rendered/03-incident-lifecycle.svg) |
| **04** | Multi-Agent Investigation Workflow | [Source](docs/diagrams/source/04-multi-agent-investigation-workflow.mmd) | [Rendered SVG](docs/diagrams/rendered/04-multi-agent-investigation-workflow.svg) |
| **05** | RAG Knowledge Base Architecture | [Source](docs/diagrams/source/05-rag-architecture.mmd) | [Rendered SVG](docs/diagrams/rendered/05-rag-architecture.svg) |
| **06** | Relational Database ER Diagram | [Source](docs/diagrams/source/06-database-er-diagram.mmd) | [Rendered SVG](docs/diagrams/rendered/06-database-er-diagram.svg) |
| **07** | Remediation Approval & Execution | [Source](docs/diagrams/source/07-remediation-approval-execution.mmd) | [Rendered SVG](docs/diagrams/rendered/07-remediation-approval-execution.svg) |
| **08** | Recovery Verification Workflow | [Source](docs/diagrams/source/08-recovery-verification-workflow.mmd) | [Rendered SVG](docs/diagrams/rendered/08-recovery-verification-workflow.svg) |
| **09** | Deployment Topology (Profiles & AWS)| [Source](docs/diagrams/source/09-deployment-architecture.mmd) | [Rendered SVG](docs/diagrams/rendered/09-deployment-architecture.svg) |

### 4.3 Engineering Planning (`docs/planning/`)
- [project-roadmap.md](docs/planning/project-roadmap.md): Complete 11-phase project roadmap and delivery milestones.
- [implementation-plan.md](docs/planning/implementation-plan.md): Detailed Work Breakdown Structure (WBS) and sprint schedule.
- [phase-acceptance-criteria.md](docs/planning/phase-acceptance-criteria.md): Strict acceptance criteria and Definition of Done (DoD) for each phase.
- [evaluation-strategy.md](docs/planning/evaluation-strategy.md): Measurable evaluation benchmarks across 8 quality dimensions.
- [risk-register.md](docs/planning/risk-register.md): 12 architectural, AI safety, and infrastructure risks with mitigations and contingency plans.

---

## 5. Development Roadmap Summary

To run the Phase 01 backend, copy `.env.example` to `.env`, fill in the database passwords and signing key, and run `docker compose up --build -d --wait`. Open `http://localhost:8000/api/v1/docs` for the API and see the [backend guide](backend/README.md) for tests and migrations.

| Phase | Title | Scope Summary | Status |
| :---: | :--- | :--- | :---: |
| **Phase 00** | Architecture & Blueprint | Architecture specifications, Mermaid diagrams, SVGs, planning docs | **COMPLETED & CORRECTED** |
| **Phase 01** | Backend Foundation & Auth | FastAPI, PostgreSQL 16, Alembic, Redis 7, Celery, Argon2id & RBAC | Implemented |
| **Phase 02** | [Target E-Commerce App](docs/target-app.md) | User, Product, Order and Payment services, synthetic traffic and bounded failure scenarios | Implemented |
| **Phase 03** | [Observability & Telemetry](docs/observability.md) | OTLP, Prometheus, Loki, Tempo, Grafana and tenant-scoped queries | Implemented |
| **Phase 04** | [ML Anomaly Detection](docs/anomaly-detection.md) | Prometheus features, rolling statistics, Isolation Forest and anomaly episodes | Implemented |
| **Phase 05** | [Incident Management](docs/incident-management.md) | Service registry, incident lifecycle, anomaly correlation, audit history and notifications | Implemented |
| **Phase 06** | [RAG Knowledge Base](docs/architecture/rag-architecture.md) | Versioned multi-format ingestion, PostgreSQL catalog, Qdrant, hybrid retrieval, incident-aware search | Implemented; live PostgreSQL/Qdrant validation pending |
| **Phase 07** | [LangGraph Investigation Engine](docs/architecture/agentic-workflow.md) | Parallel telemetry agents, RAG, evidence verification, progress API and cancellation | Implemented offline; live integration pending |
| **Phase 08** | [Evidence-based RCA and Controlled Remediation](docs/architecture/remediation-safety.md) | Ranked hypotheses, topology analysis, human approval, allowlisted local simulation, audit and recovery checks | Implemented offline; live integrations pending |
| **Phase 09** | [Enterprise AIOps Frontend](frontend/README.md) | React/Vite UI, typed API client, incident/RCA/remediation workflows, demo adapter and route protection | Implemented offline; live browser/API integration pending |
| **Phase 10** | [Standalone Demo and End-to-End Integration](docs/standalone-demo.md) | No-Docker backend demo API, correlated failure scenarios, recovery workflow and Windows scripts | Implemented offline; live infrastructure validation pending |

OpenAI model and embedding configuration is described in the [integration guide](docs/openai-integration.md).

---

## 6. Safety & Security Commitments

The following commitments describe requirements for the later operational phases.

OpsPilot enforces non-negotiable safety guardrails across all operational workflows:
- **No Arbitrary Code Execution:** Autonomous agents are strictly barred from generating or executing arbitrary shell commands, bash strings, raw Python, or raw SQL queries.
- **100% Human Approval (HITL):** In Version 1.0, **ALL remediation actions require explicit human operator approval**. Autonomous production remediation is prohibited.
- **Plan Hash Parameter Integrity:** Approvals are cryptographically bound to the SHA-256 hash of the normalized action type and parameters (`plan_hash`). Any parameter change invalidates the approval token.
- **Strictly Typed Actions:** The Phase 08 registry accepts five simulated operations with validated Pydantic parameters. Arbitrary commands and network targets are rejected.
- **Local Simulation:** Phase 08 executes only process-local simulated actions when explicitly enabled in development or test. Production execution requires a separately configured adapter and remains disabled by default.
- **Deterministic Recovery Verification:** Simulated plans compare pre/post error rate, latency, resource use and health. Missing or unhealthy signals cannot produce a completed plan. Real observation-window verification remains a production-adapter requirement.
- **PII Scrubbing:** All raw logs and stack traces pass through regex and NER masking prior to storage or LLM prompt injection.
