# OpsPilot – Frontend Architecture Specification

**Document Version:** 1.1.0  
**Status:** Approved Architectural Blueprint (Phase 00 - Reviewed & Corrected)  
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-11-18  

---

## 1. Technical Stack & Design Philosophy

The OpsPilot frontend is an enterprise-grade Single-Page Application (SPA) designed for Site Reliability Engineers (SREs), DevOps professionals, and on-call developers. The UI prioritizes **auditable transparency, low cognitive friction during crisis incidents, real-time streaming feedback, and safety controls for remediation actions**.

### Core Technologies
- **Framework:** React 18+ with TypeScript (Strict Null Checks, `noImplicitAny`)
- **Build System:** Vite (providing fast HMR and optimized production bundling)
- **Styling:** Tailwind CSS with a cohesive dark-mode-first SRE design palette (slate/zinc neutrals, semantic alert colors for P1–P4 severities)
- **Server State & Caching:** TanStack Query (React Query v5) for all server state, polling, caching, and invalidation
- **Client UI State Management:** Zustand strictly for ephemeral client-only UI state (sidebar collapsed, active filter drawer, active theme)
- **Data Visualization:** Recharts for responsive telemetry charts (Golden Signals, error rate spikes, latency histograms)
- **Real-Time Streaming:** Server-Sent Events (SSE) via `@microsoft/fetch-event-source` supporting standard Bearer token authorization headers

---

## 2. Directory and Component Hierarchy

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

Streaming is implemented using `@microsoft/fetch-event-source` to support standard HTTP authorization headers:

```typescript
// useInvestigationStream Hook Implementation Pattern
import { fetchEventSource } from '@microsoft/fetch-event-source';

export function useInvestigationStream(incidentId: string) {
  const [timeline, setTimeline] = useState<AuditableTimelineEvent[]>([]);
  const token = useAuthStore(s => s.accessToken);

  useEffect(() => {
    const ctrl = new AbortController();
    fetchEventSource(`/api/v1/incidents/${incidentId}/investigations/stream`, {
      method: 'GET',
      headers: {
        'Authorization': `Bearer ${token}`,
      },
      signal: ctrl.signal,
      onmessage(msg) {
        if (msg.event === 'agent_activity') {
          const eventData = JSON.parse(msg.data);
          setTimeline(prev => [...prev, eventData]);
        }
      },
      onerror(err) {
        console.error('SSE Stream error:', err);
      }
    });
    return () => ctrl.abort();
  }, [incidentId, token]);

  return { timeline };
}
```

---

## 5. Remediation Center (100% HITL Workflow)

The Remediation Center enforces the platform's non-negotiable safety policy:
- **No Autonomous Execution:** Every action requires human sign-off.
- **Diff & Parameter Inspection:** Visual diff showing container image revisions or replica count changes.
- **Plan Hash Verification:** The UI displays the SHA-256 `plan_hash` of the proposed action. Submitting approval sends both the token and the verified `plan_hash` to the backend.
- **Action Control Buttons:**
  - `Approve & Execute Action` (Requires `SRE_LEAD` or `ADMIN` role; prompts confirmation modal).
  - `Reject Remediation Plan` (Requires operator to input a rejection reason text string).
