# Evidence-based RCA and controlled remediation

## RCA and dependencies

`GET /api/v1/incidents/{incident_id}/rca` uses the latest completed investigation or the specified `investigation_id`. It validates stored Phase 07 evidence and report models, constructs a time-ordered evidence timeline, and traverses tenant-scoped `service_dependencies` edges in both directions. The edge direction is `(consumer, dependency)`. Upstream, downstream, possible blast radius, and observed secondary services are separate fields. Traversal has depth and node limits and handles cycles.

Reported causal hypotheses keep valid supporting and contradictory evidence IDs. Deterministic pattern candidates offer alternatives only when observed evidence mentions the pattern. Missing trace, deployment, and independent-source evidence is explicit. Symptoms come from the investigation's observed facts. A hypothesis is marked `VERIFIED` only when the Phase 07 report was verified, its root-cause text matches, at least two independent telemetry sources support it, there is no cited contradiction, and its score reaches 0.7. Otherwise it is `PROVISIONAL`; the overall result can be `INCONCLUSIVE`.

The ranking score is `0.35 × mean supporting strength + 0.25 × independent-source agreement + 0.20 × temporal fit + 0.20 × historical similarity − 0.35 × contradiction penalty`, clamped to `[0,1]`. It is an **interpretable ranking aid**, not a calibrated probability. Historical summaries are scoped to the same tenant and service. Text overlap and timing establish correlation, not causation.

## Plan and action registry

The plan proposal endpoint requires a cited hypothesis and a tenant-scoped Phase 06 runbook hit for the affected service and environment. Retrieved runbooks supply references for human review. Their text is never executed or treated as an instruction. The deterministic planner maps the hypothesis to one of five typed operations:

| Operation | Local effect |
| --- | --- |
| `restart_mock_service` | Clear a simulated failure |
| `reset_injected_failure` | Clear a simulated failure |
| `restore_known_good_configuration` | Set a validated version in simulation |
| `adjust_simulated_capacity` | Set 1–10 simulated replicas |
| `disable_simulated_faulty_feature` | Disable one of three named simulated features |

Parameter schemas reject extra fields, URLs, shell commands, and arbitrary feature names. The plan contains target, hypothesis and runbook references, expected outcome, permission requirements, risk, prerequisites, verification steps, and rollback plan. SHA-256 covers the normalized plan specification, tenant, incident, and investigation. The submitted hash must match this content during approval and execution. The hash is an integrity binding, not a secret token.

## Human gate and transitions

`proposed → pending_approval → approved → executing → verification → completed|failed`. A pending plan may instead become `rejected`. A completed or failed executed action can request rollback; a separate approver must authorize it before `executing → rolled_back|failed`. Approval expires after a configured interval (30 minutes by default). The proposer cannot approve their own action. The proposer or rollback requester cannot approve rollback. Every transition is stored with an append-only audit event and a database row lock. A conditional state claim prevents duplicate execution. A unique `(tenant, incident, idempotency_key)` prevents duplicate plan creation.

Readers need `investigation:read`; proposers need `investigation:run`; approvals need `remediation:approve`; execution and rollback need `remediation:execute`; rejection needs `remediation:reject`. Every plan lookup checks both tenant and incident. PostgreSQL composite foreign keys and forced RLS provide a second tenant boundary.

## Execution and recovery

The default production adapter is deliberately unconfigured and fails closed. `SIMULATED_REMEDIATION_ENABLED=true` enables process-local simulation only in development or test. The API registers a simulated failed service when proposing its first plan. This never changes the sample app, Kubernetes, cloud resources, or any external infrastructure. Simulation state and snapshots disappear on process restart; do not interpret a simulated `completed` result as real recovery.

Execution has a timeout and records only bounded result metadata or exception type. Recovery compares pre/post error rate, P95 latency, CPU, memory, and a service health flag. Missing signals are `inconclusive` and the plan becomes `failed`; unhealthy or insufficient improvement also becomes `failed`. These are immediate simulated observations; a future production adapter must collect fresh real telemetry over an appropriate observation window. Rollback requires fresh human approval, is one time per request, and restores the pre-action simulation snapshot.

## API

All routes are under `/api/v1/incidents/{incident_id}` and require bearer authentication.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/rca?investigation_id=` | Ranked RCA, timeline, dependency analysis |
| POST | `/remediation/plans` | Propose from investigation and hypothesis ID with idempotency key |
| GET | `/remediation/plans`, `/remediation/plans/{plan_id}` | List and inspect plans |
| POST | `/remediation/plans/{plan_id}/request-approval` | Submit plan to approval |
| POST | `/remediation/plans/{plan_id}/approve` | Approve with `plan_hash` |
| POST | `/remediation/plans/{plan_id}/reject` | Reject with reason |
| POST | `/remediation/plans/{plan_id}/execute` | Execute with `plan_hash` |
| POST | `/remediation/plans/{plan_id}/request-rollback` | Request rollback |
| POST | `/remediation/plans/{plan_id}/approve-rollback` | Approve with `rollback_hash` |
| POST | `/remediation/plans/{plan_id}/rollback` | Execute authorized rollback |
| GET | `/remediation/plans/{plan_id}/history` | Action audit |
| GET | `/report?investigation_id=` | Structured incident report |

Migration `0009` adds tenant-scoped plan and audit tables. Local tests use in-memory repository and simulated provider. Live PostgreSQL migration/RLS, Qdrant runbook search, OpenAI retrieval, and production infrastructure execution were not verified because those services are unavailable; production execution is intentionally unconfigured.
