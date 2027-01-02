# OpsPilot – REST API Architecture & Specification

**Document Version:** 1.1.0  
**Status:** Approved Architectural Blueprint (Phase 00 - Reviewed & Corrected)  
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-11-18  

---

> **Phase 11 implementation note:** The actual FastAPI route contracts remain the source of truth at `/api/v1/docs`. In explicit demo mode, `POST /api/v1/knowledge-base/documents/upload` accepts raw bytes with metadata in query parameters, requires SRE Lead or Admin, and returns HTTP 413 after more than 5 MiB. Caller-supplied `X-Request-ID` and `X-Correlation-ID` are limited to 128 safe characters; invalid IDs are replaced with generated IDs. The versioned evaluation runner is a local CLI, not an HTTP endpoint.

## 1. API Architecture Principles

All OpsPilot public and internal endpoints conform to the following standards:
1. **URI Versioning:** All endpoints are prefixed with `/api/v1/`.
2. **Stateless Authentication:** Bearer JWT tokens in the `Authorization: Bearer <token>` header.
3. **Structured Payload Formats:** Strict JSON request and response payloads validated via Pydantic v2 schemas.
4. **Error Handling (RFC 7807):** All error responses adhere to standard problem details JSON (`type`, `title`, `status`, `detail`, `instance`).
5. **Asynchronous Operations:** Long-running operations return HTTP `202 Accepted` with a task identifier and poll URI, paired with real-time Server-Sent Events (SSE) streaming.
6. **SSE Transport Security:** Supports standard `Authorization: Bearer <token>` headers (via `@microsoft/fetch-event-source`) and short-lived, single-use streaming tickets for browser `EventSource` fallbacks.

---

## 2. API Endpoints Specification

### 2.1 Authentication & Streaming Tickets

#### `POST /api/v1/auth/login`
- **Purpose:** Authenticate user credentials and issue an HS256 access JWT and an opaque refresh credential.
- **Auth:** Public.
- **Request:**
  ```json
  {
    "email": "sre_lead@enterprise.internal",
    "password": "SecurePassword123!"
  }
  ```
- **Response (200 OK):**
  ```json
  {
    "access_token": "<signed access JWT>",
    "refresh_token": "<opaque refresh credential>",
    "token_type": "bearer",
    "expires_in": 900,
    "user": {
      "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      "email": "sre_lead@enterprise.internal",
      "full_name": "Jane Doe",
      "role": "SRE_LEAD",
      "organization_id": "7ca85f64-5717-4562-b3fc-2c963f66afa7"
    }
  }
  ```

#### `POST /api/v1/auth/refresh`
- **Request:** `{"refresh_token":"<current refresh credential>"}`.
- **Response (200 OK):** A new access and refresh pair in the same format as login. The consumed credential is invalidated atomically. Expired, consumed, or inactive-user credentials receive HTTP `401`.

#### `POST /api/v1/auth/streaming-ticket`
- **Purpose:** Generate a short-lived (60-second), single-use cryptographic ticket for authenticating SSE streams in native browser environments.
- **Auth:** Bearer JWT.
- **Request:**
  ```json
  {
    "incident_id": "11a85f64-5717-4562-b3fc-2c963f66afa1"
  }
  ```
- **Response (201 Created):**
  ```json
  {
    "ticket": "st_9f821bc4e7d1a2b3c4d5e6f7",
    "expires_in": 60
  }
  ```

---

### 2.2 Service Registry

#### `GET /api/v1/services`
- **Purpose:** List all registered microservices and health metrics.
- **Auth:** Bearer JWT (Viewer, Operator, SRE_Lead, Admin).
- **Response (200 OK):** Array of Service objects with health status and active incident count.

#### `POST /api/v1/services`
- **Purpose:** Register a new microservice in the catalog.
- **Auth:** Bearer JWT (Admin, SRE_Lead).
- **Request:**
  ```json
  {
    "name": "order-service",
    "display_name": "Order Management Service",
    "description": "Handles transactional checkout and order state",
    "tier": "TIER_1",
    "repository_url": "https://github.com/org/order-service",
    "health_endpoint": "http://order-service:8080/health",
    "dependencies": ["product-service", "payment-service", "postgres"],
    "sla_availability_pct": 99.95
  }
  ```
- **Response (201 Created):** Created Service entity.

---

### 2.3 Telemetry Ingestion (Buffered via Redis Stream)

#### `POST /api/v1/telemetry/events`
- **Purpose:** Ingest telemetry batches into Redis Stream (`telemetry_stream`) for background Celery processing.
- **Auth:** Service API Key (`X-OpsPilot-API-Key`).
- **Request:**
  ```json
  {
    "service_name": "order-service",
    "batch_timestamp": "2026-11-18T10:00:00Z",
    "events": [
      {
        "event_type": "METRIC_ANOMALY",
        "metric_name": "http_request_duration_seconds_p95",
        "current_value": 3.45,
        "baseline_value": 0.12,
        "deviation_sigma": 4.8,
        "timestamp": "2026-11-18T09:59:58Z"
      }
    ]
  }
  ```
- **Response (202 Accepted):**
  ```json
  {
    "status": "QUEUED",
    "batch_id": "9bc12e45-8812-4f3e-90aa-98213e456123"
  }
  ```

---

### 2.4 Incident Management

#### `GET /api/v1/incidents`
- **Purpose:** Query incidents with filtering, sorting, and pagination.
- **Query Params:** `status`, `severity`, `service_id`, `page=1`, `page_size=20`.
- **Auth:** Bearer JWT.
- **Response (200 OK):** Paginated list of incidents.

#### `GET /api/v1/incidents/{incident_id}`
- **Purpose:** Retrieve comprehensive incident details, blast radius, and active investigation status.
- **Response (200 OK):** Detailed Incident object.

---

### 2.5 Multi-Agent Investigation & Auditable SSE Stream

#### `POST /api/v1/incidents/{incident_id}/investigations`
- **Purpose:** Trigger a new LangGraph multi-agent investigation run.
- **Auth:** Bearer JWT (Operator, SRE_Lead, Admin).
- **Response (202 Accepted):**
  ```json
  {
    "investigation_run_id": "8ca85f64-5717-4562-b3fc-2c963f66afa8",
    "incident_id": "11a85f64-5717-4562-b3fc-2c963f66afa1",
    "status": "RUNNING",
    "stream_url": "/api/v1/incidents/11a85f64-5717-4562-b3fc-2c963f66afa1/investigations/stream"
  }
  ```

#### `GET /api/v1/incidents/{incident_id}/investigations/stream`
- **Purpose:** Server-Sent Events (SSE) stream emitting auditable agent activity, tool calls, sanitized inputs/outputs, and discovered evidence (suppresses private reasoning tokens).
- **Protocol:** `text/event-stream`.
- **Auth:** Bearer JWT header OR single-use ticket in query string `?ticket=<ticket>`.
- **Sample Event Payload:**
  ```json
  {
    "event": "agent_activity",
    "data": {
      "timestamp": "2026-11-18T10:02:15Z",
      "agent_name": "log_agent",
      "action_type": "TOOL_CALL",
      "tool_name": "query_loki_logs",
      "sanitized_input": {"service": "order-service", "query": "error | timeout"},
      "summary": "Discovered 142 HikariPool connection timeout exceptions in order-service logs",
      "evidence_count": 1
    }
  }
  ```

---

### 2.6 Root Cause Analysis (RCA)

#### `GET /api/v1/incidents/{incident_id}/rca`
- **Purpose:** Retrieve synthesized Root Cause Analysis report with explicit status.
- **Auth:** Bearer JWT.
- **Response (200 OK):**
  ```json
  {
    "incident_id": "11a85f64-5717-4562-b3fc-2c963f66afa1",
    "status": "VERIFIED",
    "primary_root_cause": "PostgreSQL connection exhaustion caused by unindexed sequential scan in Order history query post release v1.4.2",
    "confidence_score": 0.94,
    "epistemic_classification": "VERIFIED_ROOT_CAUSE",
    "contributing_factors": [
      "Canary deployment deployed at 09:42 UTC without DB migration index",
      "Traffic spike of +25% during morning campaign"
    ],
    "hypotheses_evaluated": [
      {
        "hypothesis": "Payment gateway latency cascade",
        "status": "REFUTED",
        "reason": "Payment service P95 latency remained stable at 45ms"
      }
    ],
    "supporting_evidence_count": 4,
    "contradicting_evidence_count": 0
  }
  ```

---

### 2.7 Controlled Remediation & Human Approval Gate

#### `GET /api/v1/incidents/{incident_id}/remediations`
- **Purpose:** Fetch remediation plans associated with the incident, including parameter hash and approval status.
- **Response (200 OK):** List of remediation plans.

#### `POST /api/v1/remediations/{plan_id}/approve`
- **Purpose:** Human operator grants explicit cryptographic approval for remediation execution.
- **Auth:** Bearer JWT (`SRE_LEAD` or `ADMIN`).
- **Request:**
  ```json
  {
    "approval_token": "<issued approval credential>",
    "plan_hash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "reason": "Verified RCA report; rollback of deployment v1.4.2 is required to restore order service database availability."
  }
  ```
- **Response (200 OK):**
  ```json
  {
    "status": "APPROVED",
    "remediation_execution_id": "5fa85f64-5717-4562-b3fc-2c963f66afa5",
    "execution_status": "EXECUTING"
  }
  ```
- **Error Response (409 Conflict):**
  ```json
  {
    "type": "https://opspilot.internal/errors/plan-integrity-violation",
    "title": "Remediation Plan Hash Mismatch",
    "status": 409,
    "detail": "The remediation plan parameters have been modified since approval request generation. Approval rejected."
  }
  ```

#### `POST /api/v1/remediations/{plan_id}/reject`
- **Purpose:** Human operator explicitly rejects proposed remediation plan.
- **Auth:** Bearer JWT (`SRE_LEAD`, `OPERATOR`, `ADMIN`).
- **Request:**
  ```json
  {
    "reason": "Proposed pod restart will not clear database locks. Escalating to DBA on-call."
  }
  ```
- **Response (200 OK):** `{"status": "REJECTED"}`.

---

### 2.8 System Overview & Audit Logs

#### `GET /api/v1/dashboard/summary`
- **Purpose:** Single call aggregation for frontend overview cards.
- **Response (200 OK):** Active incident counts by severity, system health score, MTTD, MTTR, recent remediations.

#### `GET /api/v1/audit/logs`
- **Purpose:** Retrieve immutable audit trail for compliance and security review.
- **Query Params:** `actor_id`, `action`, `start_date`, `end_date`, `page`, `page_size`.
- **Auth:** Bearer JWT (`Admin`, `SRE_Lead`).
- **Response (200 OK):** Paginated list of AuditLog records.
