# OpsPilot – Multi-Agent Investigation Architecture (LangGraph)

## Implemented investigation engine (December 2026)

The runtime graph is `START → supervisor → triage → {log_analysis, metric_analysis, trace_analysis} → sync_telemetry → deployment_analysis → knowledge_retrieval → rca_synthesis → evidence_verification → completion → END`. An inconclusive report loops to supervisor up to `INVESTIGATION_MAX_CYCLES`. The graph has a recursion bound, per-tool timeout and overall deadline. The supervisor selects log and metric agents by default, adds trace and deployment agents for high severity or relevant symptoms, and broadens the second cycle. The parallel branches always join before synthesis, including when a source fails.

`InvestigationState` carries tenant, incident and investigation IDs; service, environment and blast radius; time window; selected agents; observations; agent findings; redacted knowledge references; hypotheses and confidence; errors, status and execution audit. The worker persists each graph delta in `investigation_runs` under PostgreSQL row security, with a Redis 7 LangGraph checkpoint and a sanitized SSE activity stream. Cancellation changes the database status and stops the worker at the next graph step; a late completion cannot overwrite it.

The restricted read-only tools query Loki error logs, Prometheus CPU/memory/request/error/latency/database/dependency signals, Phase 04 anomaly events, Tempo traces and spans, deployment records, incident details, service topology and resolved incidents. They use tenant-scoped service identifiers and bounded result counts. Missing deployment events are reported as missing evidence. The knowledge agent calls Phase 06 hybrid retrieval and keeps document IDs, chunk IDs, source references and historical incident IDs. Logs and retrieved documents are untrusted data; agents receive no shell, unrestricted network or remediation tool.

The current Phase 03 telemetry identity schema accepts the sample `user`, `product`, `order`, and `payment` services in `development`. An incident for another service or environment yields explicit unavailable telemetry evidence; the investigation does not substitute development data. Extending Phase 03 service identity and collectors is required before claiming broader production telemetry coverage.

OpenAI uses `LLM_COMPLEX_MODEL` for Pydantic structured RCA output, with `LLM_INPUT_TOKEN_BUDGET`, `LLM_OUTPUT_TOKEN_BUDGET`, `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES` and configured cost rates. The model receives redacted, bounded observations and citations. The deterministic verifier rejects unknown IDs, unsupported numeric claims and uncorroborated verified root causes. Malformed or timed-out model output becomes `INCONCLUSIVE`. The recorded usage includes input/output tokens and estimated USD; the actual bill depends on configured rates.

The authenticated API is `/api/v1/incidents/{incident_id}/investigations`: POST starts, GET lists, `GET /{run_id}` shows status/report/usage, `GET /{run_id}/evidence` shows observations and citations, `POST /{run_id}/cancel` cancels, and `GET /{run_id}/stream?ticket=...` streams sanitized activity. RBAC uses `INVESTIGATION_RUN` for start/cancel and `INVESTIGATION_READ` for viewing. The human remediation approval interrupt remains Phase 08 scope. Live PostgreSQL, Redis, Celery, Loki, Prometheus, Tempo, Qdrant and OpenAI integrations are deferred until those services are available; no Docker service was started for offline tests.

**Document Version:** 1.1.0  
**Status:** Approved Architectural Blueprint (Phase 00 - Reviewed & Corrected)  
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-11-18  

---

## 1. Architectural Philosophy & Graph Paradigm

OpsPilot orchestrates an autonomous, stateful investigation graph using **LangGraph**. The architecture separates investigation concerns into specialized agents operating over a strongly-typed shared state with explicit parallel fan-out, barrier synchronization, conditional routing, checkpoint persistence, and Human-in-the-Loop (HITL) approval gates.

```
+-------------------------------------------------------------------------------------------------------+
|                                  LANGGRAPH INVESTIGATION GRAPH                                        |
+-------------------------------------------------------------------------------------------------------+
                                           [START]
                                              |
                                              v
                                    +-------------------+
            +---------------------> |  Supervisor Node  | <-------------------+
            |                       +-------------------+                     | (Retry / Scope Refine)
            |                                 |                               |
            |                                 v                               |
            |                       +-------------------+                     |
            |                       |    Triage Node    |                     |
            |                       +-------------------+                     |
            |                                 |                               |
            |        +------------------------+------------------------+      |
            |        |                        |                        |      |
            |        v                        v                        v      |
            |  +---------------+      +---------------+      +---------------+|
            |  |  Log Analysis |      | Metric Analysis|     | Trace Analysis||
            |  |     Agent     |      |     Agent     |      |     Agent     ||
            |  +---------------+      +---------------+      +---------------+|
            |        |                        |                        |      |
            |        +------------------------+------------------------+      |
            |                                 |                               |
            |                                 v                               |
            |                       +-------------------+                     |
            |                       |  Sync Telemetry   |                     |
            |                       | (Barrier Join)    |                     |
            |                       +-------------------+                     |
            |                                 |                               |
            |                                 v                               |
            |                       +-------------------+                     |
            |                       |Deployment Analysis|                     |
            |                       |       Agent       |                     |
            |                       +-------------------+                     |
            |                                 |                               |
            |                                 v                               |
            |                       +-------------------+                     |
            |                       |   RCA Synthesis   | --------------------+ (If Inconclusive & Iter < 3)
            |                       |    (Qdrant RAG)   |
            |                       +-------------------+
            |                                 | (If Validated Hypothesis)
            |                                 v
            |                       +-------------------+
            |                       |Remediation Recom. |
            |                       |   Agent (Typed)   |
            |                       +-------------------+
            |                                 |
            |                                 v
            |                       [HUMAN APPROVAL GATE] <--- interrupt_before=["execute_remediation"]
            |                                 |
            |                                 +-------------------------------+
            |                                 | (If Approved)                 | (If Rejected / Expired)
            |                                 v                               v
            |                       +-------------------+           +-------------------+
            |                       | Execution Sandbox |           |  Escalation Node  |
            |                       | (Docker Runner)   |           |  (Page SRE Lead)  |
            |                       +-------------------+           +-------------------+
            |                                 |                               ^
            |                                 v                               |
            |                       +-------------------+                     |
            |                       |Verification Agent | --------------------+ (If Recovery Failed)
            |                       +-------------------+
            |                                 |
            |                                 v (If Recovery Verified)
            |                               [END]
            +-----------------------------------------------------------------+ (Max Iterations Exceeded)
```

---

## 2. Investigation Shared State (`InvestigationState`)

### Implemented workflow notes

Phase 07 uses a typed `InvestigationState` with append reducers for evidence, audit events, and errors. The three telemetry nodes fan out after triage and join at `sync_telemetry` before deployment correlation. A Redis 7 checkpoint saver uses ordinary hashes and sorted sets because the existing Redis image does not include RedisJSON or RediSearch. Checkpoint keys are scoped to organization, incident, and run. A separate PostgreSQL `investigation_runs` row stores the final structured RCA and sanitized audit timeline. The existing single use streaming ticket authorizes SSE; the stream sends only allowlisted audit fields.

The graph currently ends after RCA. Phase 08 will add the remediation recommendation, approval interrupt, execution, and verification nodes. This keeps an incomplete approval gate from appearing to authorize actions. Git and Kubernetes enrichment remain pending until deployment metadata and cluster access are connected. Offline tests cover graph fan-out, Redis-compatible checkpointing, bounded retries, and RCA evidence validation; live infrastructure integration and the 90 second target remain unverified.

All agents read from and append to a centralized, immutable, versioned state object:

```python
from typing import Annotated, Any, Dict, List, Optional
from typing_extensions import TypedDict
import operator

class TelemetryWindow(TypedDict):
    start_time: str      # ISO 8601 UTC
    end_time: str        # ISO 8601 UTC
    service_names: List[str]

class EvidenceItem(TypedDict):
    evidence_id: str
    evidence_type: str  # 'LOG', 'METRIC', 'TRACE', 'DEPLOYMENT'
    source_system: str  # 'LOKI', 'PROMETHEUS', 'TEMPO', 'KUBERNETES'
    summary: str
    raw_payload: Dict[str, Any]
    observed_timestamp: str
    confidence: float

class Hypothesis(TypedDict):
    hypothesis_id: str
    description: str
    supporting_evidence_ids: List[str]
    contradicting_evidence_ids: List[str]
    confidence_score: float  # 0.0 to 1.0
    status: str              # 'PROPOSED', 'VALIDATED', 'REFUTED', 'INCONCLUSIVE'

class AuditableStep(TypedDict):
    timestamp: str
    agent_name: str
    action_type: str         # 'TOOL_CALL', 'OBSERVATION', 'SYNTHESIS'
    tool_name: Optional[str]
    sanitized_input: Optional[Dict[str, Any]]
    sanitized_output: Optional[Dict[str, Any]]
    summary: str

class InvestigationState(TypedDict):
    incident_id: str
    organization_id: str
    severity: str
    alert_name: str
    telemetry_window: TelemetryWindow
    
    # State Reducers: list fields append discoveries using operator.add
    evidence_pool: Annotated[List[EvidenceItem], operator.add]
    hypotheses: Annotated[List[Hypothesis], operator.add]
    audit_timeline: Annotated[List[AuditableStep], operator.add]
    
    # Sub-agent discrete findings
    triage_notes: Optional[str]
    log_findings: Optional[Dict[str, Any]]
    metric_findings: Optional[Dict[str, Any]]
    trace_findings: Optional[Dict[str, Any]]
    deployment_findings: Optional[Dict[str, Any]]
    
    # Synthesis & Action
    rag_retrieved_context: List[Dict[str, Any]]
    root_cause_status: str   # 'PROVISIONAL', 'VERIFIED', 'INCONCLUSIVE'
    root_cause_report: Optional[Dict[str, Any]]
    remediation_plan: Optional[Dict[str, Any]]
    remediation_plan_hash: Optional[str]
    approval_status: Optional[str]  # 'PENDING', 'APPROVED', 'REJECTED', 'EXPIRED'
    execution_result: Optional[Dict[str, Any]]
    verification_result: Optional[Dict[str, Any]]
    
    # Graph execution controls
    iteration_count: int
    error_flags: List[str]
```

---

## 3. Parallel Fan-Out, Barrier Synchronization & Routing

### 3.1 Parallel Fan-Out
Following the Triage step, the workflow fans out concurrently into three specialized telemetry analysis agents:
- `log_analysis`
- `metric_analysis`
- `trace_analysis`

These agents execute independently and asynchronously, dispatching parallel I/O queries to Loki, Prometheus, and Tempo.

### 3.2 Barrier Synchronization (`sync_telemetry`)
A dedicated synchronization node `sync_telemetry` serves as the join barrier. It confirms that all three telemetry branches have either completed or timed out, merges their respective `evidence_pool` contributions, and proceeds to the `deployment_analysis` node.

### 3.3 Conditional Routing Logic (`route_after_rca`)
After the RCA Synthesis node finishes:
1. **Promote to Remediation:** If a hypothesis achieves $\ge 0.80$ confidence score and is corroborated by $\ge 2$ independent telemetry signals, it is classified as strong/verified $\rightarrow$ route to `remediation_recommendation`.
2. **Re-Investigate:** If findings are inconclusive and `iteration_count < 3`, the supervisor narrows the telemetry window or adds dependent services $\rightarrow$ increment `iteration_count` and route to `supervisor`.
3. **Escalate:** If `iteration_count >= 3` and no decisive root cause is identified $\rightarrow$ route to `escalation_node` (pages on-call SRE with inconclusive report).

---

## 4. Checkpoint Persistence & Human Approval Resumption

LangGraph provides native persistence via checkpointers (`RedisSaver` or `PostgresSaver`).

### 4.1 Pausing at the Approval Gate
```python
# The workflow compiles with an explicit interrupt before execution
app = workflow.compile(
    checkpointer=redis_checkpointer,
    interrupt_before=["execute_remediation"]
)
```
When execution reaches `execute_remediation`, LangGraph serializes the entire `InvestigationState` into Redis under the thread key:
$$\text{thread\_id} = \text{"incident\_" + incident\_id}$$
Execution pauses, and a background task notifies the frontend via SSE.

### 4.2 Resuming Execution After SRE Approval
When an authenticated SRE Lead approves the plan via `POST /api/v1/remediations/{plan_id}/approve`:
1. The backend verifies the approval token and ensures the parameter hash matches `remediation_plans.plan_hash`.
2. The API updates the state in the checkpointer:
   ```python
   config = {"configurable": {"thread_id": f"incident_{incident_id}"}}
   app.update_state(
       config,
       {"approval_status": "APPROVED", "decision_by": current_user.email},
       as_node="remediation_recommendation"
   )
   ```
3. The Celery worker resumes graph execution from the interrupted node:
   ```python
   # Passing None resumes execution from the breakpoint
   result = await app.ainvoke(None, config=config)
   ```
4. LangGraph executes `execute_remediation` inside the isolated Docker sandbox, advances to `verification`, and concludes at `END`.

---

## 5. LangGraph Workflow Code Definition

```python
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.redis import RedisSaver
import redis.asyncio as aioredis

def build_investigation_workflow(redis_url: str):
    checkpointer = RedisSaver(aioredis.from_url(redis_url))
    workflow = StateGraph(InvestigationState)

    # 1. Register Nodes
    workflow.add_node("supervisor", supervisor_node)
    workflow.add_node("triage", triage_node)
    workflow.add_node("log_analysis", log_analysis_node)
    workflow.add_node("metric_analysis", metric_analysis_node)
    workflow.add_node("trace_analysis", trace_analysis_node)
    workflow.add_node("sync_telemetry", sync_telemetry_node)
    workflow.add_node("deployment_analysis", deployment_analysis_node)
    workflow.add_node("rca_synthesis", rca_synthesis_node)
    workflow.add_node("remediation_recommendation", remediation_recommendation_node)
    workflow.add_node("execute_remediation", execute_remediation_node)
    workflow.add_node("verification", verification_node)
    workflow.add_node("escalation", escalation_node)

    # 2. Graph Edges & Parallel Fan-Out
    workflow.set_entry_point("supervisor")
    workflow.add_edge("supervisor", "triage")
    
    # Parallel Telemetry Fan-Out
    workflow.add_edge("triage", "log_analysis")
    workflow.add_edge("triage", "metric_analysis")
    workflow.add_edge("triage", "trace_analysis")
    
    # Barrier Synchronization Fan-In
    workflow.add_edge("log_analysis", "sync_telemetry")
    workflow.add_edge("metric_analysis", "sync_telemetry")
    workflow.add_edge("trace_analysis", "sync_telemetry")
    
    # Sequential Contextual Correlation
    workflow.add_edge("sync_telemetry", "deployment_analysis")
    workflow.add_edge("deployment_analysis", "rca_synthesis")

    # 3. Conditional Routing After RCA
    def route_after_rca(state: InvestigationState) -> str:
        if state.get("root_cause_status") in ["VERIFIED", "PROVISIONAL"]:
            return "remediation_recommendation"
        elif state.get("iteration_count", 1) < 3:
            return "supervisor"  # Refine scope & retry
        else:
            return "escalation"     # Max iterations exceeded

    workflow.add_conditional_edges(
        "rca_synthesis",
        route_after_rca,
        {
            "remediation_recommendation": "remediation_recommendation",
            "supervisor": "supervisor",
            "escalation": "escalation"
        }
    )

    # Remediation & Human-in-the-Loop Gate
    workflow.add_edge("remediation_recommendation", "execute_remediation")
    workflow.add_edge("execute_remediation", "verification")

    # Post-Verification Routing
    def route_after_verification(state: InvestigationState) -> str:
        v_res = state.get("verification_result") or {}
        if v_res.get("recovery_status") == "RECOVERED":
            return "end"
        return "escalation"

    workflow.add_conditional_edges(
        "verification",
        route_after_verification,
        {
            "end": END,
            "escalation": "escalation"
        }
    )
    workflow.add_edge("escalation", END)

    # 4. Compile with Checkpointer & Approval Breakpoint
    return workflow.compile(
        checkpointer=checkpointer,
        interrupt_before=["execute_remediation"]  # Mandatory 100% HITL Approval Gate
    )
```

---

## 6. Strict Epistemic Classification Rules

To prevent hallucinations and speculative diagnostic leaps, every finding must be sorted into one of four rigid epistemological categories:

| Category | Definition | Verification Threshold | Example |
| :--- | :--- | :--- | :--- |
| **Observed Fact** | Direct, indisputable metric, log line, or trace span. | Extracted raw telemetry with valid timestamp. | "HikariPool ConnectionTimeout: 100/100 active connections at 10:14:02 UTC." |
| **Correlation** | Co-occurrence of two or more facts in time or topology. | Temporal overlap $\le 5$ minutes across services. | "P95 latency surged 85s after deployment of commit `8fa21b`." |
| **Hypothesis** | Candidate causal explanation synthesized by reasoning. | Logical deduction; starts as `PROVISIONAL`. | "$H_1$: Missing index in `orders` table triggers full table scan, exhausting pool." |
| **Verified Root Cause** | Hypotheses corroborated by multi-signal concordance. | $\ge 2$ independent signals (e.g. Log + Metric) + zero unrefuted counter-evidence. | "Verified: Missing DB index in migration `0042` triggered sequential scans under peak load." |

### Inconclusive RCA Handling
If evidence is contradictory or uncorroborated, the RCA Agent **must not force a guess**. It marks `root_cause_status = "INCONCLUSIVE"`, summarizes competing hypotheses, and triggers the escalation node for human SRE investigation.
