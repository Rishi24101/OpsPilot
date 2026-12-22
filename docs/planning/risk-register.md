# OpsPilot – Architectural Risk Register & Mitigation Strategy

**Document Version:** 1.0.0  
**Status:** Approved Architectural Blueprint (Phase 00)  
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-11-18  

---

## 1. Risk Assessment Methodology

Each architectural and operational risk is quantified using a standard Risk Severity Matrix:
$$\text{Severity Score} = \text{Likelihood (1–5)} \times \text{Impact (1–5)}$$

- **Critical (20–25):** Immediate threat to platform stability, data security, or infrastructure integrity. Requires strict architectural gating.
- **High (12–19):** Significant operational friction or risk of false diagnosis. Requires proactive automated mitigations.
- **Medium (6–11):** Manageable degradation or localized failure. Handled via standard fallback patterns.
- **Low (1–5):** Minor edge cases addressed during routine development.

---

## 2. Risk Matrix Overview

```
IMPACT
  5 |          [RSK-04]    [RSK-01]     [RSK-02]
    |          [RSK-13]
  4 |                      [RSK-03]     [RSK-05]     [RSK-06]
  3 | [RSK-10]             [RSK-07]     [RSK-08]
  2 | [RSK-12]             [RSK-09]     [RSK-11]
  1 |
    +---------------------------------------------------------
         1          2          3          4          5
                              LIKELIHOOD
```

---

## 3. Comprehensive Risk Register

### RSK-01: Destructive or Erroneous Remediation Execution
- **Category:** Remediation Safety
- **Likelihood:** 3 (Moderate) | **Impact:** 5 (Catastrophic) | **Severity Score:** 15 (High)
- **Description:** An agent recommends a remediation action that could worsen an outage (e.g., dropping active database connections or restarting the wrong service cluster), or an action is executed without human oversight.
- **Mitigation Strategy:**
  1. **Strict Typed Allowlist:** The system permits only explicitly coded, typed action classes (e.g., `RestartPodAction`, `RollbackDeploymentAction`). Zero arbitrary shell, bash, Python, or SQL commands.
  2. **100% Mandatory Human-in-the-Loop (HITL):** All remediation actions in v1.0 strictly require explicit human operator approval. Zero autonomous execution permitted.
  3. **Cryptographic SHA-256 Plan Binding:** The approval request binds to `plan_hash = SHA256(action_type + canonical_json(parameters))`. Any parameter modification invalidates the approval with HTTP 409 Conflict.
  4. **Parameter Schema Validation:** Strict Pydantic regex and boundary validation on all action parameters before proposal and before execution.
- **Contingency Plan:** Automated pre-execution state snapshot; instant rollback trigger if post-remediation verification detects persistent degradation.
- **Owner:** SRE Lead / Architecture Team

---

### RSK-02: LLM Hallucination during Root Cause Analysis (RCA)
- **Category:** AI & Agentic Reasoning
- **Likelihood:** 4 (High) | **Impact:** 4 (Severe) | **Severity Score:** 16 (High)
- **Description:** The RCA Agent invents non-existent error causes, hallucinating correlations between unrelated service logs or misinterpreting baseline metrics.
- **Mitigation Strategy:**
  1. **Rigid Epistemic Classification:** The prompt and output schema strictly force findings into four segregated buckets: *Observed Facts*, *Correlations*, *Hypotheses*, and *Verified Root Causes*.
  2. **Mandatory Citation Anchoring:** Every hypothesis must explicitly list supporting `evidence_id` references matching raw Loki log lines or Prometheus metrics.
  3. **Low Temperature:** Reasoning agents use temperature $0.0$ to ensure deterministic, fact-grounded outputs.
- **Contingency Plan:** SRE operators have one-click ability to flag and override agent findings; overridden reports feed back into the evaluation testbed.
- **Owner:** Senior AI Engineer

---

### RSK-03: Indirect Prompt Injection via Untrusted Telemetry Payloads
- **Category:** Security & Data Integrity
- **Likelihood:** 3 (Moderate) | **Impact:** 4 (Severe) | **Severity Score:** 12 (High)
- **Description:** Malicious external HTTP request payloads (e.g., user-agent headers or query strings) logged by target applications contain adversarial prompts designed to jailbreak the Log Analysis Agent.
- **Mitigation Strategy:**
  1. **XML Boundary Delimitation:** All raw log lines passed into prompts are wrapped in explicit `<untrusted_telemetry_log>` tags.
  2. **System Prompt Hardening:** Agents are explicitly instructed that text within telemetry delimiters must be treated exclusively as passive observation data.
  3. **Pydantic Structured Output:** The model is not allowed to generate freeform text; responses must adhere to strict JSON schema definitions.
- **Contingency Plan:** Automated regex filtering strips known jailbreak patterns before context assembly.
- **Owner:** Security Engineer

---

### RSK-04: Customer PII Leakage to External LLM Providers
- **Category:** Compliance & Data Privacy
- **Likelihood:** 2 (Low) | **Impact:** 5 (Catastrophic) | **Severity Score:** 10 (Medium)
- **Description:** Production stack traces containing customer credit cards, email addresses, or authorization tokens are transmitted unredacted to external LLM APIs (OpenAI/Anthropic/Gemini).
- **Mitigation Strategy:**
  1. **Automated Ingestion PII Scrubber:** Regex scrubbers validate credit cards (Luhn check), emails, and JWT tokens upon ingestion.
  2. **Named Entity Recognition (NER):** High-speed entity masking models redact person names and IP addresses before storage or agent context assembly.
  3. **Zero Data Retention Agreements:** Enterprise API agreements with LLM providers ensuring inputs are not used for model training.
- **Contingency Plan:** Immediate token revocation and incident notification if an unmasked credential is detected in audit logs.
- **Owner:** Security & Compliance Lead

---

### RSK-05: Telemetry Flood & Ingestion Backpressure during Major Outages
- **Category:** Observability & Infrastructure
- **Likelihood:** 4 (High) | **Impact:** 4 (Severe) | **Severity Score:** 16 (High)
- **Description:** During a cascading failure, target applications emit millions of error logs per second, overwhelming the ingestion webhook, Loki, or Prometheus.
- **Mitigation Strategy:**
  1. **Decoupled Asynchronous Buffering:** Ingestion endpoints push raw telemetry into Redis streams; background Celery workers process batches asynchronously.
  2. **Dynamic Sampling & Rate Limiting:** High-frequency error bursts are deduplicated and sampled at the OpenTelemetry Collector layer.
  3. **Max Query Limits:** Sub-agent tools enforce strict query limits (max 500 log lines per query) to avoid memory exhaustion.
- **Contingency Plan:** Circuit breaker cuts off non-essential telemetry tailing when Redis queue depth exceeds 10,000 items.
- **Owner:** SRE / Backend Engineer

---

### RSK-06: Vector Retrieval Irrelevance (RAG Semantic Drift)
- **Category:** RAG & Knowledge Base
- **Likelihood:** 4 (High) | **Impact:** 3 (Moderate) | **Severity Score:** 12 (High)
- **Description:** Qdrant returns irrelevant runbook chunks or outdated post-mortems that confuse the RCA Agent.
- **Mitigation Strategy:**
  1. **Strict Metadata Pre-Filtering:** Queries MUST enforce `organization_id`, `service_name`, and `doc_type` prior to vector search.
  2. **Single Baseline Dense Model (1536 dim):** Uses `text-embedding-3-small` with cosine similarity, ensuring exact dimension matching and lower token costs.
  3. **Explicit Provenance Attribution:** Chunks retain document ID, file path, header hierarchy, and token spans so agents cite verified text.
  4. **Optional Hybrid/Reranking Scope:** Hybrid search (BM25) and cross-encoder reranking are architected as modular add-ons if baseline dense recall falls below 0.85.
- **Contingency Plan:** Runbook versioning; outdated runbooks are archived and excluded from active retrieval collections.
- **Owner:** Senior AI Engineer

---

### RSK-07: LangGraph Agent Infinite Loops or Cyclic Deadlocks
- **Category:** Agentic Orchestration
- **Likelihood:** 3 (Moderate) | **Impact:** 3 (Moderate) | **Severity Score:** 9 (Medium)
- **Description:** Supervisor Agent fails to determine a decisive root cause and loops repeatedly between telemetry query agents, exhausting token budgets and delaying MTTR.
- **Mitigation Strategy:**
  1. **Deterministic Fan-Out / Barrier Synchronization:** Log, Metric, and Trace analysis execute in parallel branches and join at a synchronization barrier (`sync_telemetry`) before RCA.
  2. **Hard Iteration Bounds:** `InvestigationState` maintains an `iteration_count` field capped at 3 cycles.
  3. **State Graph Recursion Limits:** LangGraph compiled with `recursion_limit=15`.
  4. **Global Timeout:** Overall Celery task timeout enforced at 180 seconds.
  5. **Checkpointer State Persistence:** Graph uses `RedisSaver` to persist state across interruptions and safely resumes via `app.ainvoke(None, config=config)` after human approval.
- **Contingency Plan:** Upon reaching iteration limit or missing critical telemetry, graph transitions to `INCONCLUSIVE` / `ESCALATED` and alerts the on-call SRE with partial findings.
- **Owner:** Agentic AI Engineer

---

### RSK-08: Container Sandbox Escape or Privilege Escalation
- **Category:** Remediation Infrastructure
- **Likelihood:** 2 (Low) | **Impact:** 5 (Catastrophic) | **Severity Score:** 10 (Medium)
- **Description:** Compromised or malicious remediation code attempts to break out of the runner container to access the host Docker daemon or cluster network.
- **Mitigation Strategy:**
  1. **No Host Sockets or Mounts:** Runner container never mounts `/var/run/docker.sock` or host filesystems.
  2. **Dropped Linux Capabilities:** Container launched with `--cap-drop=ALL` and `--read-only` root filesystem.
  3. **Scoped Kubernetes RBAC:** Remediation runner uses a dedicated ServiceAccount restricted strictly to deployment rollout and pod restart verbs.
- **Contingency Plan:** Container is forcibly terminated after 120 seconds; all container egress is monitored via VPC flow logs.
- **Owner:** Security Engineer / SRE Lead

---

### RSK-09: Multi-Tenant Data Leakage across Organizations
- **Category:** Multi-Tenancy & Data Security
- **Likelihood:** 2 (Low) | **Impact:** 4 (Severe) | **Severity Score:** 8 (Medium)
- **Description:** Buggy database queries return incident data or runbooks belonging to a different tenant organization, or cross-tenant foreign key references are inserted.
- **Mitigation Strategy:**
  1. **Composite Foreign Key Integrity:** All child tables enforce `UNIQUE (organization_id, id)` and composite foreign keys `FOREIGN KEY (organization_id, parent_id) REFERENCES parent(organization_id, id)`, preventing cross-tenant references at the database schema level.
  2. **Connection-Pool Safe RLS:** PostgreSQL Row-Level Security policies use `SET LOCAL app.current_org_id = :org_id;` strictly inside explicit transaction blocks (`session.begin()`), auto-reverting on commit/rollback, with `DISCARD ALL` on pool check-in.
  3. **FastAPI Tenant Context Middleware:** Automatic tenant extraction from signed JWT tokens injected into scoped SQLAlchemy sessions.
  4. **Partitioned Qdrant Payloads:** Mandatory payload filters enforce `organization_id` on all vector similarity searches.
- **Contingency Plan:** Automated integration tests in CI verify that cross-tenant queries return empty sets or HTTP 403, and cross-tenant foreign keys are rejected with integrity errors.
- **Owner:** Backend Lead

---

### RSK-10: Celery Worker Exhaustion during Multiple Concurrent Incidents
- **Category:** Backend Scalability
- **Likelihood:** 2 (Low) | **Impact:** 3 (Moderate) | **Severity Score:** 6 (Medium)
- **Description:** Simultaneous P1 incidents across multiple services exhaust Celery worker threads, causing delayed investigation runs.
- **Mitigation Strategy:**
  1. **Queue Prioritization:** P1 incidents route to a dedicated high-priority queue (`investigation_high`).
  2. **Autoscaling Workers:** Celery worker pods on ECS/K8s scale horizontally based on queue depth metrics.
- **Contingency Plan:** Graceful queue backpressure alerts SREs when worker utilization exceeds 85%.
- **Owner:** SRE Lead

---

### RSK-11: Observability Tooling Network Latency & Timeout
- **Category:** Integration & Reliability
- **Likelihood:** 3 (Moderate) | **Impact:** 2 (Minor) | **Severity Score:** 6 (Medium)
- **Description:** Prometheus, Loki, or Tempo queries take $> 15\text{s}$ during network congestion, causing sub-agent timeouts.
- **Mitigation Strategy:**
  1. **Sub-Agent Timeouts & Circuit Breakers:** 5-second query timeouts wrapped with `tenacity` exponential retry.
  2. **Graceful Fallback:** If Tempo is unreachable, investigation proceeds using Log and Metric evidence alone with lowered confidence score.
- **Contingency Plan:** Logged warning in agent findings; incident state indicates partial telemetry availability.
- **Owner:** Backend Engineer

---

### RSK-12: LLM Provider Outage or Rate Limit Depletion
- **Category:** Third-Party Dependency
- **Likelihood:** 2 (Low) | **Impact:** 3 (Moderate) | **Severity Score:** 6 (Medium)
- **Description:** Primary LLM API (e.g., OpenAI) experiences an outage or returns HTTP 429 Rate Limit Exceeded during an active investigation.
- **Mitigation Strategy:**
  1. **Multi-Provider Fallback:** LangChain model abstraction allows automatic fallback (e.g., Primary: OpenAI `gpt-4o` $\rightarrow$ Secondary: Anthropic `claude-3-5-sonnet` $\rightarrow$ Tertiary: Google `gemini-1.5-pro`).
  2. **Tiered Token Quotas:** Token usage tracking in Redis prevents sudden quota depletion.
- **Contingency Plan:** System falls back to rule-based triage and notifies the on-call engineer that AI investigation is temporarily in degraded mode.
- **Owner:** Senior AI Engineer

---

### RSK-13: Remediation Plan Tampering or Stale Approval Race Condition
- **Category:** Remediation Security & Integrity
- **Likelihood:** 2 (Low) | **Impact:** 5 (Catastrophic) | **Severity Score:** 10 (Medium)
- **Description:** An operator approves a remediation plan, but the underlying parameters are modified (either via race condition, re-triage, or adversary) prior to execution, leading to unintended changes running in the target cluster.
- **Mitigation Strategy:**
  1. **Immutable Cryptographic SHA-256 Plan Hash:** The approval record binds strictly to `plan_hash = SHA256(action_type + canonical_json(parameters))`.
  2. **Atomic Hash Validation at Execution Time:** The execution endpoint re-computes `computed_hash = SHA256(action_type + canonical_json(parameters))` from the incoming execution request and asserts `computed_hash == approval.plan_hash`. If mismatched, execution is aborted immediately with HTTP 409 Conflict.
  3. **Strict 30-Minute Approval Expiration:** Approval records expire after 30 minutes; stale approvals cannot be executed.
  4. **RBAC & Append-Only Audit Trail:** Approvals require `SRE_LEAD` or `ADMIN` roles; every validation failure is written to immutable PostgreSQL `audit_logs`.
- **Contingency Plan:** Instant abortion of Celery task execution, alerting on-call lead of potential tampering or stale plan state.
- **Owner:** Security Engineer / SRE Lead
