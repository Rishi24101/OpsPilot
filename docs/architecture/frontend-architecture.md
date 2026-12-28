# OpsPilot – Frontend Architecture Specification

**Document Version:** 1.1.0  
**Status:** Phase 09 implementation added; Phase 00 blueprint retained below
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-12-28

---

## Phase 09 implementation

The implementation is in [`frontend/`](../../frontend/). It uses React 18, TypeScript, Vite, Tailwind CSS, TanStack Query, React Router, Recharts and Lucide icons. Route components load on demand. Small client-only preferences use React state and `localStorage`; auth credentials are held in `sessionStorage` because the current backend refresh endpoint accepts a refresh credential in the request body. No provider key is sent to or shown in the UI. See the [frontend setup guide](../../frontend/README.md) for commands and API contracts.

`VITE_DATA_MODE=api` is the default. `VITE_DATA_MODE=demo` explicitly selects fictional in-memory fixtures and displays a Demo Mode badge; API errors never trigger fixture fallback. All views use a typed `Gateway` interface, with separate API and demo adapters. Global search navigates to incident filters. Environment selection filters the current service and incident views. The notification center derives incident updates from the current incident list because no organization notification-list endpoint exists. Profile and organization settings are read-only where the backend has no edit route. Mean time to detect is shown as unavailable because the incident API does not expose a separate detection timestamp.

Remediation uses the backend's role map: `SRE_LEAD`/`ADMIN` approve, `OPERATOR`/`ADMIN` execute, and the proposer cannot approve their own action. The UI shows the plan hash, risk, parameters, citations and verification steps, then requires typed target confirmation for approval and execution. The backend remains the authority for every permission and state transition. The local simulated provider never changes real infrastructure.

## 1. Technical Stack & Design Philosophy

The OpsPilot frontend is an enterprise-grade Single-Page Application (SPA) designed for Site Reliability Engineers (SREs), DevOps professionals, and on-call developers. The UI prioritizes **auditable transparency, low cognitive friction during crisis incidents, real-time streaming feedback, and safety controls for remediation actions**.

### Core Technologies
- **Framework:** React 18+ with TypeScript (Strict Null Checks, `noImplicitAny`)
- **Build System:** Vite (providing fast HMR and optimized production bundling)
- **Styling:** Tailwind CSS with a cohesive dark-mode-first SRE design palette (slate/zinc neutrals, semantic alert colors for P1–P4 severities)
- **Server State & Caching:** TanStack Query (React Query v5) for all server state, polling, caching, and invalidation
- **Client UI State Management:** React state and browser-local preferences for sidebar, theme and filters
- **Data Visualization:** Recharts for responsive telemetry charts (Golden Signals, error rate spikes, latency histograms)
- **Real-Time Streaming:** Bounded SSE reader with a one-time ticket issued by the authenticated backend

---

## 2. Directory and Component Hierarchy

The tree below is the Phase 00 reference layout. The implemented file organization is documented in [`frontend/README.md`](../../frontend/README.md); the API gateway is centralized in `frontend/src/api/data.ts`.

```
frontend/
├── index.html
├── vite.config.ts
├── tailwind.config.js
├── tsconfig.json
├── package.json
└── src/
    ├── main.tsx                      # App entrypoint
    ├── App.tsx                       # Router configuration & providers
    ├── api/                          # HTTP client and endpoint bindings
    │   ├── client.ts                 # Axios / Fetch wrapper with JWT interceptor
    │   ├── incidents.ts              # Incident API functions
    │   ├── investigations.ts         # Agent investigation endpoints
    │   ├── remediation.ts            # Action approval & execution endpoints
    │   ├── telemetry.ts              # Metric queries for dashboard
    │   └── services.ts               # Service registry API
    ├── components/                   # Reusable UI component library
    │   ├── common/                   # Button, Card, Badge, Modal, Input, Spinner
    │   ├── layout/                   # Sidebar, Header, Breadcrumbs, TenantSelector
    │   ├── charts/                   # GoldenSignalChart, LatencyAreaChart, AnomalyScatter
    │   ├── timeline/                 # AuditableTimelineItem, ToolCallCard, EvidenceBadge
    │   ├── diff/                     # ConfigDiffViewer, ActionParamInspector
    │   └── rca/                      # HypothesisCard, EvidenceBadge, FactCorrelationMatrix
    ├── hooks/                        # Custom React hooks
    │   ├── useAuth.ts                # Authentication & RBAC permissions
    │   ├── useIncidents.ts           # React Query hooks for incidents
    │   ├── useInvestigationStream.ts # SSE hook streaming auditable agent timeline
    │   └── useTelemetry.ts           # Real-time metric polling hook
    ├── pages/                        # 12 Route pages
    │   ├── Dashboard/                # System Overview page
    │   ├── Services/                 # Service Registry & Dependency Map
    │   ├── Incidents/                # Incident List with filtering & tabs
    │   ├── IncidentDetails/          # Incident Command Center
    │   ├── InvestigationTimeline/    # Auditable Real-Time Multi-Agent Timeline
    │   ├── RootCauseAnalysis/        # Deep RCA Report & Evidence Synthesis
    │   ├── RemediationCenter/        # Action Approval & Execution Hub (100% HITL)
    │   ├── HistoricalIncidents/      # Post-Mortem Search & MTTR Analytics
    │   ├── KnowledgeBase/            # Runbook Explorer & Ingestion Manager
    │   ├── UserManagement/           # User & Role administration
    │   ├── AuditLogs/                # Security & Action Audit Trail
    │   └── Settings/                 # Telemetry & LLM Provider Configuration
    ├── store/                        # Zustand client UI state stores
    │   ├── useUIStore.ts             # Sidebar collapsed, dark mode, toast stack
    │   └── useFilterStore.ts         # Global incident/service filter state
    └── types/                        # TypeScript domain interfaces
```

---

## 3. Auditable Investigation Timeline (Replacing Private Reasoning Display)

To satisfy enterprise compliance and security standards, the frontend **never exposes raw chain-of-thought tokens or private LLM reasoning traces**. Instead, the investigation timeline presents a structured, verifiable, auditable activity log:

```
+---------------------------------------------------------------------------------------------------+
| AUDITABLE INVESTIGATION TIMELINE                                                                  |
+---------------------------------------------------------------------------------------------------+
|                                                                                                   |
| [10:01:10 UTC]  Triage Agent                                                                      |
|                 Action: Scope Window & Blast Radius                                               |
|                 Target Services: order-service, payment-service, postgres                         |
|                 Window: 2026-11-18T09:45:00Z to 2026-11-18T10:05:00Z                              |
|                                                                                                   |
| [10:01:14 UTC]  Log Analysis Agent                                                                |
|                 Tool Call: query_loki_logs                                                        |
|                 Input: {service: "order-service", query: "error | timeout", limit: 500}           |
|                 Output: 142 matches for 'HikariPool-1 - Connection is not available'             |
|                 Evidence Discovered: [EV-001] DB Connection Pool Starvation                       |
|                                                                                                   |
| [10:01:16 UTC]  Metrics Analysis Agent                                                            |
|                 Tool Call: query_prometheus                                                       |
|                 Input: {query: "hikaricp_connections_active{service='order-service'}"}           |
|                 Output: Active connections = 100/100 (100% saturation for 12m)                    |
|                 Evidence Discovered: [EV-002] Active DB Connections Saturation                    |
|                                                                                                   |
| [10:01:25 UTC]  Root Cause Analysis Agent                                                         |
|                 Action: Synthesized Provisional Hypotheses                                        |
|                 Hypothesis H1: Connection leak post-deploy v1.4.2 (Confidence: 0.94)              |
|                 Corroborated by: [EV-001], [EV-002]                                               |
|                 Status: VERIFIED_ROOT_CAUSE                                                       |
|                                                                                                   |
| [10:01:30 UTC]  Remediation Recommendation Agent                                                  |
|                 Proposed Action: RollbackDeploymentAction                                         |
|                 Target Service: order-service | Revision: v1.4.1                                  |
|                 Plan Hash: e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855      |
|                 Status: Awaiting Human Approval (SRE_LEAD required)                               |
+---------------------------------------------------------------------------------------------------+
```

### Event Payload Interface
```typescript
interface AuditableTimelineEvent {
  timestamp: string;
  agentName: 'supervisor' | 'triage_agent' | 'log_agent' | 'metric_agent' | 'trace_agent' | 'deployment_agent' | 'rca_agent' | 'remediation_agent';
  actionType: 'TASK_START' | 'TOOL_CALL' | 'TOOL_RESULT' | 'EVIDENCE_DISCOVERED' | 'HYPOTHESIS_FORMED' | 'TASK_COMPLETE';
  toolName?: string;
  sanitizedInput?: Record<string, unknown>;
  sanitizedOutput?: Record<string, unknown>;
  summary: string;
  evidenceId?: string;
  status: 'PENDING' | 'SUCCESS' | 'FAILED';
}
```

---

## 4. Real-Time Streaming Architecture

The frontend first calls `POST /api/v1/auth/streaming-ticket` with an authenticated bearer request and the incident ID. It then opens `GET /api/v1/incidents/{incident_id}/investigations/{run_id}/stream?ticket=...` with a short-lived, single-use ticket. A bounded stream parser accepts sanitized `data:` frames and aborts on route change. Investigation status and evidence also poll through TanStack Query, so a stream interruption does not hide the persisted result. The ticket is never stored persistently.

---

## 5. Remediation Center (100% HITL Workflow)

The Remediation Center enforces the platform's non-negotiable safety policy:
- **No Autonomous Execution:** Every action requires human sign-off.
- **Plan Inspection:** The center shows action parameters, target, cited runbook, risk, prerequisites, verification and rollback plan.
- **Plan Hash Verification:** The UI displays the SHA-256 `plan_hash`; approval and execution submit it separately to the backend. Rollback uses a separate request-bound hash.
- **Human Actions:** Propose, request approval, approve/reject, execute, request/approve rollback and rollback each have a confirmation step. Approval and execution are separate role-gated operations. Rejection requires a reason.
