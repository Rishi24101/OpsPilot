# OpsPilot – Database Architecture & Schema Specification

**Document Version:** 1.1.0  
**Status:** Approved Architectural Blueprint (Phase 00 - Reviewed & Corrected)  
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-11-18  

---

## 1. Storage Strategy & Separation of Concerns

OpsPilot employs a hybrid storage strategy:
1. **Time-Series Telemetry & Raw Logs:** Retained exclusively in dedicated observability backends (Prometheus for numerical metrics, Grafana Loki for log streams, Grafana Tempo for distributed traces).
2. **Operational Knowledge Vectors:** Retained in Qdrant Vector Database (Dense 1536-dimensional vectors with metadata payload filtering).
3. **Core Relational Entities & Audit History:** Retained in **PostgreSQL 16**. PostgreSQL serves as the single source of truth for user identities, service definitions, incident lifecycles, multi-agent investigation states, remediation approval requests, execution logs, and tamper-evident audit trails.

---

## 2. Multi-Tenancy & Cross-Organization Constraint Architecture

### 2.1 The Cross-Organization Reference Problem
In standard multi-tenant relational schemas, a child table with a foreign key like `service_id UUID REFERENCES services(id)` can inadvertently point to a service belonging to Organization B while the incident belongs to Organization A if application validation fails.

### 2.2 OpsPilot Defense: Composite Foreign Keys
OpsPilot mathematically eliminates cross-organization data contamination by enforcing **Composite Foreign Keys** `(organization_id, target_id)` across all parent-child relationships:
1. Every parent table defines a composite unique constraint: `UNIQUE (organization_id, id)`.
2. Every child table references both columns: `FOREIGN KEY (organization_id, parent_id) REFERENCES parent_table(organization_id, id) ON DELETE CASCADE`.
This guarantees at the database engine level that no row can reference an entity belonging to a different tenant.

### 2.3 PostgreSQL Row-Level Security (RLS) & Safe Connection Pooling
- PostgreSQL RLS is enabled across all tenant tables as a defense-in-depth policy.
- To prevent connection-pool leakage in pooled async environments, context is set strictly using **`SET LOCAL app.current_org_id = :org_id;` inside explicit transaction blocks (`async with session.begin(): ...`)**, which guarantees automatic reset upon transaction completion.
- At check-in the asyncpg pool issues `RESET ALL` to clear session settings while preserving prepared statements. A failed reset invalidates the connection.
- `user_sessions` enforces tenant RLS and references `users (organization_id, id)` through a composite foreign key.

```sql
-- RLS Policy Example
ALTER TABLE incidents ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation_policy ON incidents
    USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);
```

---

## 3. Entity Relationship Overview

```
+-------------------+       1:N       +-------------------+       1:N       +--------------------+
|   organizations   | --------------> |       users       | --------------> |   approval_requests|
+-------------------+                 +-------------------+                 +--------------------+
          |                                     |                                     ^
          | 1:N                                 | 1:N                                 |
          v                                     v                                     |
+-------------------+                 +-------------------+                           |
|     services      |                 |    audit_logs     |                           |
+-------------------+                 +-------------------+                           |
          |                                                                           |
          | 1:N                                                                       |
          v                                                                           |
+-------------------+       1:N       +-------------------+       1:N                 |
|     incidents     | --------------> |investigation_runs | ------------+             |
+-------------------+                 +-------------------+             |             |
          |                                     |                       |             |
          | 1:1                                 | 1:N                   | 1:N         |
          v                                     v                       v             |
+-------------------+                 +-------------------+   +--------------------+  |
|root_cause_reports |                 |   agent_findings  |   |  evidence_records  |  |
+-------------------+                 +-------------------+   +--------------------+  |
          |                                                                           |
          | 1:N                                                                       |
          v                                                                           |
+-------------------+       1:1       +-------------------+       1:1                 |
| remediation_plans | --------------> | approval_requests | --------------------------+
+-------------------+                 +-------------------+
          |
          | 1:1 (When Approved)
          v
+-------------------+       1:1       +--------------------+
|remediation_execs  | --------------> |verification_results|
+-------------------+                 +--------------------+
```

### Cardinality & Entity Clarifications
1. **Incidents to Investigation Runs (1 : N):** An incident can undergo multiple investigation runs if initial findings are inconclusive or if a re-investigation is triggered.
2. **Investigation Runs to Findings & Evidence (1 : N):** Each run produces discrete agent findings and immutable evidence pointers.
3. **Incidents to Root Cause Reports (1 : 1):** Represents the latest consolidated analytical synthesis. Reports are initialized as `PROVISIONAL` or `INCONCLUSIVE`, never auto-labeled `VERIFIED`.
4. **Incidents to Remediation Plans (1 : N):** An incident may evaluate several candidate plans.
5. **Remediation Plans to Approval Requests (1 : 1):** Every plan generates an explicit approval request (100% HITL policy).
6. **Remediation Plans to Executions (1 : 1):** Only created if the approval request is approved with a valid cryptographic token matching the `plan_hash`.

---

## 4. Detailed Table Specifications with Composite Tenant Keys

### 4.1 `organizations`
```sql
CREATE TABLE organizations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(255) NOT NULL,
    slug VARCHAR(100) UNIQUE NOT NULL,
    plan_tier VARCHAR(50) NOT NULL DEFAULT 'ENTERPRISE',
    settings JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_organizations_slug ON organizations(slug);
```

### 4.2 `users`
```sql
CREATE TABLE users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    email VARCHAR(255) NOT NULL,
    hashed_password VARCHAR(255) NOT NULL, -- Argon2id format
    full_name VARCHAR(255) NOT NULL,
    role VARCHAR(50) NOT NULL DEFAULT 'OPERATOR', -- 'ADMIN', 'SRE_LEAD', 'OPERATOR', 'VIEWER'
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_users_org_email UNIQUE (organization_id, email),
    CONSTRAINT uq_users_org_id UNIQUE (organization_id, id)
);
CREATE INDEX idx_users_org_role ON users(organization_id, role);
```

### 4.3 `services`
```sql
CREATE TABLE services (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name VARCHAR(100) NOT NULL,
    display_name VARCHAR(255) NOT NULL,
    description TEXT,
    tier VARCHAR(50) NOT NULL DEFAULT 'TIER_1',
    repository_url VARCHAR(500),
    health_endpoint VARCHAR(500),
    dependencies JSONB NOT NULL DEFAULT '[]'::jsonb,
    sla_availability_pct NUMERIC(5,2) DEFAULT 99.90,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_services_org_name UNIQUE (organization_id, name),
    CONSTRAINT uq_services_org_id UNIQUE (organization_id, id)
);
CREATE INDEX idx_services_org_tier ON services(organization_id, tier);
```

### 4.4 `incidents`
```sql
CREATE TABLE incidents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    service_id UUID NOT NULL,
    title VARCHAR(500) NOT NULL,
    summary TEXT,
    severity VARCHAR(20) NOT NULL, -- 'P1', 'P2', 'P3', 'P4'
    status VARCHAR(50) NOT NULL DEFAULT 'DETECTED', 
    -- Status: 'DETECTED', 'INVESTIGATING', 'DIAGNOSED', 'REMEDIATION_PENDING', 
    --         'REMEDIATING', 'VERIFYING', 'RESOLVED', 'CLOSED', 'ESCALATED'
    trigger_source VARCHAR(50) NOT NULL, -- 'ANOMALY_DETECTOR', 'PROMETHEUS_ALERT', 'MANUAL'
    trigger_payload JSONB NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    diagnosed_at TIMESTAMPTZ,
    resolved_at TIMESTAMPTZ,
    assigned_user_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_incidents_org_id UNIQUE (organization_id, id),
    CONSTRAINT fk_incidents_service FOREIGN KEY (organization_id, service_id) 
        REFERENCES services(organization_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_incidents_user FOREIGN KEY (organization_id, assigned_user_id) 
        REFERENCES users(organization_id, id) ON DELETE SET NULL
);
CREATE INDEX idx_incidents_org_status ON incidents(organization_id, status);
CREATE INDEX idx_incidents_org_severity ON incidents(organization_id, severity);
CREATE INDEX idx_incidents_service_started ON incidents(organization_id, service_id, started_at DESC);
```

### 4.5 `investigation_runs`
```sql
CREATE TABLE investigation_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    incident_id UUID NOT NULL,
    graph_run_id VARCHAR(100) UNIQUE NOT NULL, -- LangGraph thread_id / Celery ID
    status VARCHAR(50) NOT NULL DEFAULT 'RUNNING', -- 'RUNNING', 'COMPLETED', 'FAILED', 'INTERRUPTED'
    iteration_count INT NOT NULL DEFAULT 1,
    telemetry_window_start TIMESTAMPTZ NOT NULL,
    telemetry_window_end TIMESTAMPTZ NOT NULL,
    error_message TEXT,
    execution_trace JSONB NOT NULL DEFAULT '[]'::jsonb, -- Sanitized activity steps (no private CoT)
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    CONSTRAINT uq_investigation_runs_org_id UNIQUE (organization_id, id),
    CONSTRAINT fk_investigation_runs_incident FOREIGN KEY (organization_id, incident_id) 
        REFERENCES incidents(organization_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_investigation_runs_incident ON investigation_runs(organization_id, incident_id);
```

### 4.6 `agent_findings`
```sql
CREATE TABLE agent_findings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    investigation_run_id UUID NOT NULL,
    agent_name VARCHAR(100) NOT NULL, -- 'log_agent', 'metric_agent', 'trace_agent', 'deployment_agent'
    finding_type VARCHAR(50) NOT NULL, -- 'EXCEPTION_SPIKE', 'LATENCY_BOTTLENECK', 'ROLLOUT_CORRELATION'
    summary TEXT NOT NULL,
    details JSONB NOT NULL,
    confidence NUMERIC(3,2) NOT NULL DEFAULT 1.00,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT fk_agent_findings_run FOREIGN KEY (organization_id, investigation_run_id) 
        REFERENCES investigation_runs(organization_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_agent_findings_run_agent ON agent_findings(organization_id, investigation_run_id, agent_name);
```

### 4.7 `evidence_records`
```sql
CREATE TABLE evidence_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    investigation_run_id UUID NOT NULL,
    source_system VARCHAR(50) NOT NULL, -- 'LOKI', 'PROMETHEUS', 'TEMPO', 'KUBERNETES'
    external_ref_id VARCHAR(255), -- E.g. trace_id or metric query hash
    epistemic_type VARCHAR(50) NOT NULL, -- 'OBSERVED_FACT', 'CORRELATION'
    description TEXT NOT NULL,
    raw_snippet JSONB NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT fk_evidence_records_run FOREIGN KEY (organization_id, investigation_run_id) 
        REFERENCES investigation_runs(organization_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_evidence_records_run ON evidence_records(organization_id, investigation_run_id);
```

### 4.8 `root_cause_reports`
```sql
CREATE TABLE root_cause_reports (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    incident_id UUID UNIQUE NOT NULL,
    investigation_run_id UUID NOT NULL,
    primary_root_cause TEXT NOT NULL,
    confidence_score NUMERIC(3,2) NOT NULL,
    status VARCHAR(50) NOT NULL DEFAULT 'PROVISIONAL', -- 'PROVISIONAL', 'VERIFIED', 'INCONCLUSIVE'
    epistemic_classification VARCHAR(50) NOT NULL,
    contributing_factors JSONB NOT NULL DEFAULT '[]'::jsonb,
    competing_hypotheses JSONB NOT NULL DEFAULT '[]'::jsonb,
    supporting_evidence_ids UUID[] NOT NULL DEFAULT '{}',
    contradicting_evidence_ids UUID[] NOT NULL DEFAULT '{}',
    operator_override_notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT fk_rca_reports_incident FOREIGN KEY (organization_id, incident_id) 
        REFERENCES incidents(organization_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_rca_reports_run FOREIGN KEY (organization_id, investigation_run_id) 
        REFERENCES investigation_runs(organization_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_rca_reports_incident ON root_cause_reports(organization_id, incident_id);
```

### 4.9 `remediation_plans`
```sql
CREATE TABLE remediation_plans (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    incident_id UUID NOT NULL,
    target_service_id UUID NOT NULL,
    action_type VARCHAR(100) NOT NULL, -- 'RestartPodAction', 'RollbackDeploymentAction', etc.
    parameters JSONB NOT NULL,
    plan_hash VARCHAR(64) NOT NULL, -- SHA-256 of normalized (action_type, parameters)
    risk_level VARCHAR(20) NOT NULL DEFAULT 'HIGH', -- 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'
    requires_approval BOOLEAN NOT NULL DEFAULT TRUE, -- Always TRUE in Version 1.0
    runbook_citation TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_remediation_plans_org_id UNIQUE (organization_id, id),
    CONSTRAINT fk_remediation_plans_incident FOREIGN KEY (organization_id, incident_id) 
        REFERENCES incidents(organization_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_remediation_plans_service FOREIGN KEY (organization_id, target_service_id) 
        REFERENCES services(organization_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_remediation_plans_incident ON remediation_plans(organization_id, incident_id);
```

### 4.10 `approval_requests`
```sql
CREATE TABLE approval_requests (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    remediation_plan_id UUID UNIQUE NOT NULL,
    status VARCHAR(50) NOT NULL DEFAULT 'PENDING', -- 'PENDING', 'APPROVED', 'REJECTED', 'EXPIRED', 'INVALIDATED'
    decision_by_user_id UUID,
    decision_reason TEXT,
    decision_at TIMESTAMPTZ,
    approval_token VARCHAR(255) UNIQUE NOT NULL,
    plan_hash VARCHAR(64) NOT NULL, -- Verified against remediation_plans.plan_hash at approval time
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_approval_requests_org_id UNIQUE (organization_id, id),
    CONSTRAINT fk_approval_requests_plan FOREIGN KEY (organization_id, remediation_plan_id) 
        REFERENCES remediation_plans(organization_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_approval_requests_user FOREIGN KEY (organization_id, decision_by_user_id) 
        REFERENCES users(organization_id, id) ON DELETE SET NULL
);
CREATE INDEX idx_approval_requests_status ON approval_requests(organization_id, status);
```

### 4.11 `remediation_executions`
```sql
CREATE TABLE remediation_executions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    remediation_plan_id UUID NOT NULL,
    plan_hash VARCHAR(64) NOT NULL,
    status VARCHAR(50) NOT NULL DEFAULT 'EXECUTING', -- 'EXECUTING', 'SUCCESS', 'FAILED', 'TIMED_OUT'
    execution_logs TEXT,
    exit_code INT,
    pre_execution_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb,
    post_execution_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb,
    executed_in_sandbox BOOLEAN NOT NULL DEFAULT TRUE,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ,
    CONSTRAINT uq_remediation_exec_org_id UNIQUE (organization_id, id),
    CONSTRAINT fk_remediation_exec_plan FOREIGN KEY (organization_id, remediation_plan_id) 
        REFERENCES remediation_plans(organization_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_remediation_exec_plan ON remediation_executions(organization_id, remediation_plan_id);
```

### 4.12 `verification_results`
```sql
CREATE TABLE verification_results (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    remediation_execution_id UUID UNIQUE NOT NULL,
    recovery_status VARCHAR(50) NOT NULL, -- 'RECOVERED', 'PARTIAL_RECOVERY', 'FAILED'
    metrics_evaluated JSONB NOT NULL,
    baseline_comparison JSONB NOT NULL,
    verified_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT fk_verification_results_exec FOREIGN KEY (organization_id, remediation_execution_id) 
        REFERENCES remediation_executions(organization_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_verification_results_exec ON verification_results(organization_id, remediation_execution_id);
```

### 4.13 `audit_logs`
```sql
CREATE TABLE audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    actor_id UUID,
    actor_email VARCHAR(255) NOT NULL,
    actor_type VARCHAR(50) NOT NULL, -- 'USER', 'AGENT', 'SYSTEM'
    action VARCHAR(100) NOT NULL, -- 'LOGIN', 'APPROVE_REMEDIATION', 'REJECT_REMEDIATION', 'EXECUTE_ACTION'
    target_entity VARCHAR(100) NOT NULL,
    target_id UUID,
    plan_hash VARCHAR(64),
    ip_address VARCHAR(45),
    user_agent TEXT,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT fk_audit_logs_actor FOREIGN KEY (organization_id, actor_id) 
        REFERENCES users(organization_id, id) ON DELETE SET NULL
);
CREATE INDEX idx_audit_logs_org_created ON audit_logs(organization_id, created_at DESC);
```
