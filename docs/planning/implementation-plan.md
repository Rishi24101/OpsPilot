# OpsPilot – Detailed Implementation Plan & Work Breakdown Structure (WBS)

**Document Version:** 1.0.0  
**Status:** Approved Architectural Blueprint (Phase 00)  
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-11-18  

---

## 1. Overview & Execution Strategy

This implementation plan establishes a detailed Work Breakdown Structure (WBS) across all eleven engineering phases. Development strictly follows a modular, dependency-ordered sequence:
1. **Infrastructure & Data Contracts First:** Establishing database models, Alembic migrations, and Pydantic schemas before business logic.
2. **Deterministic Observability Before Agents:** Ensuring metrics, logs, and traces are reliable and queryable before building LLM reasoning agents.
3. **Safety & Sandboxing Before Auto-Remediation:** Implementing the allowlist registry, risk policy engine, and human approval gates prior to writing execution runner code.

---

## 2. Work Breakdown Structure (WBS)

```
OpsPilot Project
├── 00. Architecture & Blueprint [Current Phase]
│   ├── 00.1 Technical Architecture Specifications
│   ├── 00.2 System & Workflow Diagrams (Source + Rendered)
│   └── 00.3 Engineering Roadmap & Risk Register
├── 01. Backend Foundation & Core Auth
│   ├── 01.1 Repository & Project Scaffolding
│   ├── 01.2 Database Engine, Base Models & Composite Tenant Foreign Keys
│   ├── 01.3 Authentication (Argon2id, JWT) & Tenant RLS with SET LOCAL
│   └── 01.4 Redis 7 & Celery 5.x Worker Setup
├── 02. Target E-Commerce Application
│   ├── 02.1 Microservices Implementation (User, Product, Order, Payment)
│   ├── 02.2 Synthetic Traffic Generator
│   └── 02.3 Controlled Chaos & Fault Injection Harness
├── 03. Observability & Telemetry Infrastructure
│   ├── 03.1 OpenTelemetry Collector & SDK Instrumentation
│   ├── 03.2 Prometheus Metrics Pipeline
│   ├── 03.3 Grafana Loki Log Pipeline
│   ├── 03.4 Grafana Tempo Distributed Tracing Pipeline
│   └── 03.5 Baseline Grafana Dashboards
├── 04. ML Anomaly Detection Engine
│   ├── 04.1 Ingestion Webhook & PII Redactor
│   ├── 04.2 Rolling Feature Engineering Pipeline
│   ├── 04.3 Statistical Baseline Detectors (Z-Score & IQR)
│   ├── 04.4 Unsupervised Isolation Forest Model (Uncalibrated Rank Scoring)
│   └── 04.5 Multi-Signal Anomaly Correlator
├── 05. Incident Management Core
│   ├── 05.1 Service Registry & Dependency Map
│   ├── 05.2 Sliding Window Deduplication Engine
│   ├── 05.3 Incident State Machine & Scoring
│   └── 05.4 Real-Time Notification & SSE Dispatcher (with Streaming Tickets)
├── 06. RAG Operational Knowledge Base
│   ├── 06.1 Qdrant Vector Collection (Single Dense 1536-dim text-embedding-3-small)
│   ├── 06.2 Document Ingestion, Markdown Chunking & Tenant Metadata Filter
│   ├── 06.3 Simple Dense Cosine Retrieval Pipeline & Provenance Attribution
│   └── 06.4 Optional Future Scope: Hybrid Search (BM25) & Reranking
├── 07. LangGraph Multi-Agent Investigation Engine
│   ├── 07.1 State Definition & RedisSaver Checkpointer Infrastructure
│   ├── 07.2 Supervisor & Triage Agents
│   ├── 07.3 Parallel Fan-Out (Log, Metric, Trace) & sync_telemetry Barrier Join
│   ├── 07.4 Deployment Analysis Agent
│   ├── 07.5 RCA Synthesis Agent & Epistemic Classifier (Provisional/Verified/Inconclusive)
│   └── 07.6 Auditable Investigation Timeline Streamer (SSE, No Private CoT)
├── 08. Controlled Remediation & Recovery Verification
│   ├── 08.1 Allowlisted Typed Action Registry (Zero Arbitrary Code)
│   ├── 08.2 100% Human-in-the-Loop (HITL) Gate & SHA-256 Plan Hash Integrity
│   ├── 08.3 Graph Interruption & Resumption Lifecycle (ainvoke(None))
│   ├── 08.4 Ephemeral Docker Sandbox Execution Runner (CAP_DROP_ALL)
│   └── 08.5 Deterministic Recovery Verification Agent
├── 09. React TypeScript Frontend Console
│   ├── 09.1 SPA Shell, Layout & Tailwind Design System
│   ├── 09.2 Overview Dashboard & Service Registry
│   ├── 09.3 Incident Management & Detail Command Center
│   ├── 09.4 Auditable AI Investigation Timeline View (Sanitized Events)
│   ├── 09.5 Root Cause Analysis & Evidence Matrix View
│   └── 09.6 Remediation Center & Cryptographic Approval Modal
└── 10. End-to-End Testing, Security & Deployment
    ├── 10.1 Full Lifecycle E2E Integration Suite
    ├── 10.2 High-Throughput Load Testing (Locust)
    ├── 10.3 Security, PII & Sandbox Penetration Audit
    ├── 10.4 8-Dimension Evaluation Benchmark Suite
    ├── 10.5 Resource-Aware Local Docker Compose Profiles (core, observability, target-app)
    └── 10.6 AWS Cloud Production Deployment Manifests
```

---

## 3. Sprint-by-Sprint Implementation Schedule

| Sprint / Phase | Focus Module | Primary Technical Deliverable | Target Timeline |
| :--- | :--- | :--- | :--- |
| **Phase 00** | System Blueprint | Architecture docs, Diagrams, Roadmap, Evaluation Strategy, Review Report | Sprint 0 (Done) |
| **Phase 01** | Backend Core | FastAPI, PostgreSQL, Composite FKs, RLS SET LOCAL, Redis 7, Celery 5.x, Argon2id | Sprint 1 |
| **Phase 02** | Target App | E-Commerce microservices, Traffic generator, Chaos APIs | Sprint 2 |
| **Phase 03** | Observability | OTel Collector, Prometheus, Loki, Tempo, Dashboards | Sprint 3 |
| **Phase 04** | ML Detection | Ingestion pipeline, PII scrub, Z-Score, Isolation Forest rank scores | Sprint 4 |
| **Phase 05** | Incident Core | Deduplication, State machine, Service registry, REST API, SSE streaming | Sprint 5 |
| **Phase 06** | RAG Knowledge | Qdrant 1536d dense vectors, Chunkers, Tenant filter, Source attribution | Sprint 6 |
| **Phase 07** | Multi-Agent | LangGraph supervisor, Parallel fan-out, Barrier join, RCA epistemic synthesis | Sprint 7 |
| **Phase 08** | Remediation | Allowlist registry, 100% HITL gate, SHA-256 plan hash, Docker sandbox | Sprint 8 |
| **Phase 09** | Frontend SPA | React 18, Vite, TanStack Query, Auditable SSE timeline, Recharts | Sprint 9 |
| **Phase 10** | Validation & Ops| E2E tests, 8-dimension evaluations, Docker profiles (core/obs/app), AWS deploy | Sprint 10 |

---

## 4. Phase Dependencies and Critical Path

```
Phase 00 (Architecture)
   │
   ▼
Phase 01 (Backend Foundation)
   │
   ├──────────────────────────────┐
   ▼                              ▼
Phase 02 (Target E-Commerce)   Phase 06 (RAG Knowledge Base)
   │                              │
   ▼                              │
Phase 03 (Observability Stack)    │
   │                              │
   ▼                              │
Phase 04 (ML Anomaly Detection)   │
   │                              │
   ▼                              │
Phase 05 (Incident Management) ───┤
   │                              │
   ▼                              ▼
Phase 07 (LangGraph Multi-Agent Investigation)
   │
   ▼
Phase 08 (Controlled Remediation & Verification)
   │
   ▼
Phase 09 (React TypeScript Frontend)
   │
   ▼
Phase 10 (E2E Testing, Security & Cloud Deployment)
```

The **Critical Path** runs through:  
`Phase 00` $\rightarrow$ `Phase 01` $\rightarrow$ `Phase 02` $\rightarrow$ `Phase 03` $\rightarrow$ `Phase 04` $\rightarrow$ `Phase 05` $\rightarrow$ `Phase 07` $\rightarrow$ `Phase 08` $\rightarrow$ `Phase 09` $\rightarrow$ `Phase 10`.

Any delay in Phase 03 (Observability) or Phase 05 (Incident Core) directly delays downstream AI agent orchestration and UI integration.
