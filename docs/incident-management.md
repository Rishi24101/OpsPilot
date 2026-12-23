# Incident management

The service registry extends the telemetry service IDs already used by Prometheus and anomaly detection. Services have an owner, criticality, health, deployment version, activation flag, and tenant-bound dependencies. Existing service records receive defaults during migration. Incident, anomaly-reference, comment, history, and correlation tables use composite tenant foreign keys and forced PostgreSQL row-level security.

## Lifecycle

```mermaid
flowchart LR
  DETECTED --> INVESTIGATING --> DIAGNOSED --> REMEDIATION_PENDING --> REMEDIATING --> VERIFYING --> RESOLVED --> CLOSED
  VERIFYING --> REMEDIATING
  RESOLVED --> INVESTIGATING
  CLOSED --> INVESTIGATING
  DETECTED --> ESCALATED
  INVESTIGATING --> ESCALATED
  ESCALATED --> INVESTIGATING
```

The API validates every transition against `TRANSITIONS` in `backend/app/services/incidents.py`. `ESCALATED` and `FAILED` are supported exception paths. Resolution requires a summary. Reopening clears the resolution timestamp. A client supplies the current incident version on each state, assignment, and severity update. PostgreSQL locks the row while applying changes, and a stale version returns HTTP 409. History entries retain the actor, old and new values, and timestamp. Investigation execution and remediation execution will have their own state when those systems are introduced.

| Current state | Allowed next states |
| --- | --- |
| DETECTED | INVESTIGATING, ESCALATED, FAILED |
| INVESTIGATING | DIAGNOSED, ESCALATED, FAILED |
| DIAGNOSED | REMEDIATION_PENDING, ESCALATED, FAILED |
| REMEDIATION_PENDING | REMEDIATING, INVESTIGATING, ESCALATED, FAILED |
| REMEDIATING | VERIFYING, ESCALATED, FAILED |
| VERIFYING | RESOLVED, REMEDIATING, ESCALATED, FAILED |
| ESCALATED | INVESTIGATING, FAILED |
| FAILED | INVESTIGATING, ESCALATED |
| RESOLVED | INVESTIGATING, CLOSED |
| CLOSED | INVESTIGATING |

## Database relationships

```mermaid
erDiagram
  TELEMETRY_SERVICES ||--o{ SERVICE_DEPENDENCIES : depends_on
  TELEMETRY_SERVICES ||--o{ INCIDENTS : primary_service
  INCIDENTS ||--o{ INCIDENT_EVENTS : contains
  ANOMALY_EVENTS ||--o| INCIDENT_EVENTS : referenced_by
  INCIDENTS ||--o{ INCIDENT_HISTORY : audited_by
  INCIDENTS ||--o{ INCIDENT_COMMENTS : discussed_in
  INCIDENTS ||--o{ INCIDENT_CORRELATIONS : related_to
  INCIDENTS ||--o{ INCIDENT_NOTIFICATIONS : publishes
```

## Classification and correlation

Priority uses the canonical P1–P4 contract. A critical service with a critical anomaly, at least 20% HTTP errors, or at least 0.1 business failures per second receives P1. Other high impact anomalies receive P2. Major anomalies or at least 1% HTTP errors receive P3. Remaining anomalies receive P4. The decision is deterministic and can be changed by an authorized operator with an audit entry.

One scheduled worker scans unreferenced anomaly episodes and queues ingestion. A PostgreSQL advisory transaction lock serializes ingestion per tenant. A unique tenant/anomaly key ensures that retrying a task cannot add the same anomaly twice. Automatic grouping requires the same service, an incident that is still active, and an overlapping five-minute interval. Each reference records the correlation explanation and anomaly fingerprint. Incidents on other services remain separate. Operators can link related incidents with a written explanation.

The anomaly snapshot, rather than a trained model score, supplies severity evidence. The first anomaly ID and service ID form a deterministic incident fingerprint. All user-facing incident reads and writes are tenant scoped. The database role can insert history, comments, and correlation entries but cannot update or delete them.

Critical creation, assignment, escalation, resolution, and reopening write notification records in the incident transaction. A scheduled delivery worker publishes pending records through the `NotificationProvider` interface to an organization-specific Redis channel. Each payload includes a notification UUID so subscribers can deduplicate a delivery retried after a worker crash. Redis Pub/Sub delivery reaches connected subscribers; durable consumer delivery requires a persistent provider.

## API

Use a bearer access token. `VIEWER` can read incidents and services. `OPERATOR` can create and manage incidents. `SRE_LEAD` and `ADMIN` can also manage services.

| Request | Purpose |
| --- | --- |
| `GET/POST /api/v1/services` | List or register services |
| `PATCH/DELETE /api/v1/services/{id}` | Update or deactivate a service |
| `GET/POST /api/v1/incidents` | Search or create incidents |
| `GET /api/v1/incidents/dashboard` | Active counts by priority |
| `GET /api/v1/incidents/{id}` | Incident detail |
| `POST /api/v1/incidents/{id}/transitions` | Validated state change |
| `POST /api/v1/incidents/{id}/assignment` | Assign an active user |
| `POST /api/v1/incidents/{id}/severity` | Override priority with audit history |
| `POST /api/v1/incidents/{id}/comments` | Add a comment or internal note |
| `GET /api/v1/incidents/{id}/history` | Audit history |
| `GET/POST /api/v1/incidents/{id}/related` | Inspect or link related incidents |
| `GET /api/v1/incidents/{id}/events` | Referenced anomalies and explanations |

Example transition body:

```json
{"status":"INVESTIGATING","version":1}
```

The `incidents` list accepts `status`, `severity`, `search`, `limit`, and `offset`. Responses use the existing RFC 7807 error handler. The incident ID is the stable interface for a later investigation run.

## Evaluation

Unit tests verify deterministic fingerprints, P1–P4 classification, five-minute grouping boundaries, and lifecycle rules. The isolated PostgreSQL suite verifies migration, tenant isolation, retry idempotency, and a concurrent burst of 50 additional anomalies grouped into one incident. That burst produced 51 anomaly references and one incident, giving a duplicate incident rate of 0% for this constructed same-service case. Automated correlation precision and recall require a labelled dataset containing both related and unrelated failures and are pending. The detector benchmark in [anomaly detection](anomaly-detection.md) measures its earlier anomaly stage.
