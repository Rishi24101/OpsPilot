# Phase 03 observability and telemetry

Phase 03 connects the four sample e-commerce services to the OpsPilot telemetry query API. The target emits logs, metrics, and traces through OpenTelemetry. PostgreSQL stores service identity and deployment metadata. Redis and Celery queue bounded imports of actual service startup events. Prometheus, Loki, and Tempo retain the raw signals.

## Start the Compose stacks

1. Copy `.env.example` to `.env` and configure the core and target database credentials, the core JWT key, and the target internal service token.
2. Start the core with `docker compose up --build -d --wait`. Register an OpsPilot organization through `POST /api/v1/auth/register` or use an existing one for the local lab. Set `TELEMETRY_ORGANIZATION_ID` to the organization UUID from the registration response.
3. Generate four distinct random values for `OTLP_USER_TOKEN`, `OTLP_PRODUCT_TOKEN`, `OTLP_ORDER_TOKEN`, and `OTLP_PAYMENT_TOKEN`. Set a separate `OBS_GRAFANA_PASSWORD`.
4. Start observability and connect the core and target.

```powershell
docker compose -f docker-compose.phase03.yml up --build -d --wait
docker compose -f docker-compose.yml -f docker-compose.phase03.core.yml up --build -d --wait
docker compose -f docker-compose.phase02.yml -f docker-compose.phase03.target.yml up --build -d --wait
```

The base core and target files also run independently. The Phase 03 overlays join the relevant services to the named observability networks after the observability project creates them. Use a unique `OBS_NETWORK_PREFIX` for a second lab on the same Docker engine. Grafana binds to `127.0.0.1:3000`, with the initial user `admin`. Set `OBS_GRAFANA_PORT` for another local port. The databases and raw telemetry stores have no published host ports.

## Architecture

```mermaid
flowchart LR
    subgraph Target[Target services]
        User -->|validate customer| Data[Local PostgreSQL databases]
        Order -->|reserve inventory| Product
        Order -->|simulate payment| Payment
        Order -->|validate existence| User
    end
    Target -->|"OTLP HTTP with per-service bearer tokens"| Collector
    Collector -->|"scraped every 5s"| Prometheus
    Collector -->|"OTLP logs"| Loki
    Collector -->|"OTLP traces"| Tempo
    Prometheus --> Grafana
    Loki --> Grafana
    Tempo --> Grafana
    Prometheus --> Query[OpsPilot typed telemetry queries]
    Loki --> Query
    Tempo --> Query
    Query --> Registry[PostgreSQL service and deployment registry]
    Query --> Redis --> Celery
    Loki --> Celery --> Registry
```

### Collector configuration

The [Collector configuration](../observability/collector/config.yml) listens on HTTP ports 4318–4321 for User, Product, Order, and Payment respectively. A bearer extension validates the token independently on each receiver. Pipelines discard incoming resource identities and apply the configured organization, service, and development environment. The application emits only allowlisted fields. The Collector drops extraneous attributes and applies a second redaction pass for common credential and email text in log bodies.

The Collector limits OTLP requests to 1 MiB, monitors memory once per second, and batches up to 512 items per export. Loki and Tempo use separate 64-batch memory queues, three-second export timeouts, and up to 20 seconds of backoff. Prometheus scrapes every five seconds. The target uses bounded in-memory trace and log queues and exports metrics every five seconds. A prolonged Collector or storage outage can drop signals, while checkout continues independently. Prometheus retains up to 72 hours or 512 MB. Loki and Tempo use 72-hour retention on their local volumes.

| Component | Pinned version |
| --- | --- |
| OpenTelemetry Python SDK and OTLP HTTP exporter | 1.30.0 |
| Collector Contrib | 0.120.0 |
| Prometheus | 3.2.1 |
| Grafana Loki | 3.4.2 |
| Grafana Tempo | 2.7.1 |
| Grafana | 11.5.2 |

### Trace propagation

```mermaid
sequenceDiagram
    participant C as Customer
    participant O as Order
    participant U as User
    participant P as Product
    participant Y as Payment
    C->>O: POST /orders with optional W3C traceparent
    O-->>C: HTTP 202 with traceparent and request ID
    Note over O: Store trace context with durable workflow state
    O->>U: Client span and traceparent for customer validation
    O->>P: Client span and traceparent for reservation
    O->>Y: Client span and traceparent for simulated payment
    O->>P: Client span and traceparent for commit or release
```

The server spans use route templates. Dependency spans identify the peer and HTTP method. Order transition and payment persistence spans identify PostgreSQL without recording SQL, parameters, headers, or customer identifiers. The durable order context lets reconciliation attempts join the original trace after a process restart. The local lab records every span so synthetic failures can be evaluated.

### Log schema

| Fields | Meaning |
| --- | --- |
| `timestamp`, `severity` | UTC event timestamp and INFO, WARN, or ERROR severity |
| `service`, `environment`, `deployment_version` | Producer name, environment, and software version |
| `request_id`, `trace_id`, `span_id` | Correlation fields, nullable for process events |
| `route`, `operation` | Route template and HTTP method or named workflow operation |
| `status_code`, `error_type`, `duration_ms` | HTTP or workflow result, safe error classification, and elapsed milliseconds |
| `event_id` | Process startup event UUID used to deduplicate deployment imports |

Loki indexes only the trusted organization, service, and environment. Correlation fields remain in the log body. The query API validates its returned schema and omits unexpected fields.

### Metrics catalogue

| Prometheus metric | Type and meaning |
| --- | --- |
| `opspilot_http_requests_total` | Counter by route template, method, and status class |
| `opspilot_http_request_errors_total` | HTTP 5xx counter with the same bounded dimensions |
| `opspilot_http_request_duration_seconds_bucket` | Request latency histogram with second-based boundaries |
| `opspilot_http_active_requests` | In-flight request gauge |
| `opspilot_process_cpu_utilization` | CPU fraction relative to one logical core |
| `opspilot_process_memory_bytes` | Process RSS gauge in bytes |
| `opspilot_db_connections_in_use`, `opspilot_db_connections_capacity` | Checked-out connections and configured pool capacity |
| `opspilot_order_failures_total`, `opspilot_payment_failures_total` | Terminal failure counters by bounded outcome |
| `opspilot_dependency_duration_seconds_bucket` | Outbound HTTP duration histogram by dependency and outcome |

Use `rate(opspilot_http_requests_total[1m])` for throughput. The error ratio uses 5xx throughput divided by total throughput. Dashboard and API quantiles use histogram buckets for P50, P95, and P99. Control routes, health checks and documentation routes are excluded from the exported application request metrics. Raw URLs, customer IDs, trace IDs and request IDs are never metric dimensions.

## Grafana and OpsPilot queries

Grafana provisions Prometheus, Loki, and Tempo and installs **OpsPilot Target Golden Signals** and **OpsPilot Target Dependencies and Saturation**. Select one or more services in the dashboard. Generate normal traffic with the [Phase 02 traffic generator](phase-02-target-app.md#generate-traffic). In Loki Explore, open a log entry's **Trace ID** link to navigate to Tempo.

Use the OpenAPI UI at `http://localhost:8000/api/v1/docs` or send a bearer access token in the request header. A user with service management permission can enroll `user`, `product`, `order`, and `payment` through `PUT /api/v1/telemetry/services/by-name/{name}`. Queries resolve the returned service UUID inside the caller's organization. A service outside the configured organization returns HTTP 404.

Example requests under `/api/v1/telemetry`:

| Request | Result |
| --- | --- |
| `GET /services` | Registered service UUIDs and identities |
| `GET /services/{id}/logs?limit=50&trace_id={hex}` | Structured logs, optionally correlated to one trace |
| `GET /services/{id}/metrics?metric=p95` | Bounded latency series, selected from a fixed catalogue |
| `GET /services/{id}/traces/{trace_id}` | Correlated spans, with every Tempo resource checked against the tenant mapping |
| `GET /services/{id}/errors` | Error classifications from up to 200 recent ERROR records |
| `GET /services/{id}/health` | Estimated health based on five minutes of traffic and 5xx rates |
| `POST /services/{id}/deployments/sync` | Queues a Celery job to import up to 200 startup events from the last 24 hours |
| `GET /services/{id}/deployments` | PostgreSQL deployment records, deduplicated by event UUID |

Supply timezone-aware `start` and `end` ISO 8601 values for historical queries. The default window is one hour and the maximum is 24 hours. The query API limits response size and uses an allowlist of metric templates. Health is unknown when traffic or measurements are missing, degraded at 5% 5xx or more, and unavailable at 99% 5xx or more. This estimate is separate from application readiness.

## Verification and troubleshooting

Install `backend/requirements-dev.txt` and `target_app/requirements.txt` into the test environment. Run the in-process SDK tests with `python -m pytest target_app/tests/test_telemetry.py` and the core query tests from `backend` with `python -m pytest tests/test_telemetry.py`. For the live suite, export the Compose environment values to the pytest process and set `OBS_TEST_LIVE=1`. Supply core access tokens for the mapped organization and an unrelated organization using `OBS_TEST_CORE_TOKEN` and `OBS_TEST_OTHER_TOKEN`. Set `OBS_TEST_COMPOSE_PROJECT` and `OBS_TEST_TARGET_PROJECT` to isolated project names beginning with `opspilot-phase03-` and `OBS_TEST_ENV_FILE` to the observability environment file. Run `python -m pytest target_app/tests/test_observability_integration.py`. The live suite temporarily stops and restarts the isolated Collector.

| Symptom | Check |
| --- | --- |
| Collector rejects OTLP | Verify the service-specific port and token. Inspect `docker compose -f docker-compose.phase03.yml logs collector`. |
| Log entries arrive without a matching trace | Use the response trace ID and check Tempo after batching. Confirm the target uses the Phase 03 overlay. |
| Grafana panels are empty | Generate traffic and allow two scrapes. Inspect datasource health and check that the chosen time range includes the requests. |
| OpsPilot returns HTTP 404 for a service | Check the organization UUID configured in the core and Collector. Enroll the service and use the returned UUID with a token for the same organization. |
| Deployment list is empty | Verify startup logs in Loki, then queue a sync and check the Celery worker logs and queue health. |

The lab uses one configured organization and trusted Docker hosts. Per-service ingestion tokens and API authorization enforce producer identity and tenant scope within that model. Grafana administrators and containers on the private query network have direct access to the lab stores. The local stores use single-process deployments and plain HTTP on Docker networks. No raw metrics or logs are staged in Redis or PostgreSQL. Deployment imports are initiated explicitly so the sample needs no scheduler. These choices keep the local setup small and leave production isolation and orchestration to later deployment work.

References: [Loki native OTLP ingestion](https://grafana.com/docs/loki/latest/send-data/otel/) and [Tempo query HTTP API](https://grafana.com/docs/tempo/latest/api_docs/).
