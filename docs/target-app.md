# Sample e-commerce target

The sample application provides four FastAPI services backed by four isolated PostgreSQL 16 databases. It uses synthetic customer profiles, a seeded catalogue, integer USD cents and simulated payment decisions. The standalone target emits JSON request logs and propagates W3C trace context. The [Phase 03 guide](observability.md) explains how to enable OTLP export and query the resulting telemetry.

## Start the stack

Copy `.env.example` to `.env` and set `TARGET_DB_PASSWORD` and `TARGET_INTERNAL_TOKEN` to separate random values. Leave `TARGET_FAULTS_ENABLED=false` for normal use. Set a separate random `TARGET_FAULT_TOKEN` and opt in with `TARGET_FAULTS_ENABLED=true` for fault scenarios in a disposable development stack.

```powershell
docker compose -f docker-compose.target.yml up --build -d --wait
docker compose -f docker-compose.target.yml ps
```

| Service | Local OpenAPI UI | Operations |
| --- | --- | --- |
| User | `http://127.0.0.1:8080/docs` | Register, lookup, update profile, validate existence |
| Product | `http://127.0.0.1:8081/docs` | Browse, create, update metadata, restock, reserve, commit and release |
| Order | `http://127.0.0.1:8082/docs` | Submit and follow a durable checkout |
| Payment | `http://127.0.0.1:8083/docs` | Simulate, inspect and reconcile a payment decision |

The original `docker-compose.yml` runs the OpsPilot core independently. The target's Compose project is `opspilot-target`, with its own networks and volumes. Override the four host ports with `TARGET_USER_PORT`, `TARGET_PRODUCT_PORT`, `TARGET_ORDER_PORT` and `TARGET_PAYMENT_PORT`. Business endpoints use loopback bindings. Internal inventory and payment operations also require the `X-Target-Internal-Token` header.

### Service architecture

```mermaid
flowchart LR
    Shopper["Synthetic traffic generator"]
    subgraph Target["Isolated target Compose project"]
        U["User API"] --- UDB[("Customer DB")]
        P["Product API"] --- PDB[("Catalogue DB")]
        O["Order API and recovery worker"] --- ODB[("Order DB")]
        Pay["Payment API"] --- PayDB[("Payment DB")]
    end
    Shopper --> U
    Shopper --> P
    Shopper --> O
```

The APIs share a service network. Each database can be reached only by its API on a dedicated internal network. Compose places memory, CPU and process limits on each container.

### Service dependencies

```mermaid
flowchart LR
    Order -->|"GET existence"| User
    Order -->|"PUT reserve, commit or release"| Product
    Order -->|"PUT simulate or cancel"| Payment
```

Order sends a single HTTP attempt per workflow step. The client bounds connection, pool acquisition and response time. Recoverable failures schedule a new attempt with capped backoff and per-order jitter. Four due orders are processed at a time. Other operations can still reach the service while a dependency is down.

### Database design

| Database | Tables and consistency rules |
| --- | --- |
| Customer | `customers` has a UUID primary key, unique normalized email and timestamped profiles. |
| Catalogue | `products` has a SKU primary key and constrained available and reserved quantities. `reservations` has a primary key of order UUID. `reservation_items` snapshots unit prices with a composite primary key of order and SKU. A single local transaction locks SKUs in sorted order and reserves every item together. |
| Order | `orders` stores the order UUID, canonical item list, customer UUID, locked prices, workflow state, retry time, deadline and trace context. Partial and customer indexes support recovery and lookup. |
| Payment | `payments` has one immutable decision per order UUID. Unique insertion serializes payment and cancellation. |

Each service applies its versioned SQL files from `target_app/migrations/<service>/` at startup. A PostgreSQL transaction and advisory lock serialize migration application. The database records applied filenames in `schema_migrations`. Append a new numbered file for later schema changes.

## Place and follow an order

Create a synthetic customer with `POST /customers` on the User Service. Take the returned ID and submit a JSON body to `POST /orders` on the Order Service:

```json
{
  "customer_id": "fb23d769-abe4-442d-8f98-495c04492b01",
  "items": [{"sku": "keyboard", "quantity": 1}, {"sku": "mouse", "quantity": 2}],
  "payment_method": "demo-approved"
}
```

Send a UUID in the `Idempotency-Key` header and reuse it for retries of the same purchase. A changed payload with the same ID returns HTTP 409. The API responds with HTTP 202 while work is pending and a `Location` for polling `GET /orders/{id}`. Each order holds up to ten distinct SKUs. Use `demo-declined` for a deterministic simulated decline.

```mermaid
stateDiagram-v2
    [*] --> VALIDATING
    VALIDATING --> RESERVING: customer exists
    VALIDATING --> REJECTED: missing customer or deadline
    RESERVING --> PAYING: complete reservation with price snapshots
    RESERVING --> REJECTED: insufficient inventory
    RESERVING --> RELEASING: reservation deadline elapsed
    PAYING --> PAYING: timeout or unavailable dependency
    PAYING --> FINALIZING: payment succeeded
    PAYING --> RELEASING: payment declined or cancelled
    FINALIZING --> CONFIRMED: inventory commitment acknowledged
    RELEASING --> REJECTED: inventory release acknowledged
```

Every workflow transition is committed to the Order database. A recovery worker resumes due work after restart and uses a PostgreSQL advisory lock per order. Product and Payment operations use the same order UUID and apply their changes in local transactions. If a payment response is lost, repeating the operation returns the earlier decision. After the deadline, the worker asks Payment to resolve or cancel the operation. If Payment already succeeded, the worker commits inventory. A cancellation wins only if no payment decision exists and prevents a late payment attempt from succeeding. Orders with ambiguous payment status hold inventory until the decision can be reconciled. The default deadline is 45 seconds and can be set with `TARGET_ORDER_TIMEOUT_SECONDS`.

## Failure scenarios

Each opted-in service accepts `POST /_control/scenarios` with `Authorization: Bearer <fault control token>`. Only one scenario can be active per service. Send `kind`, `duration_seconds` from 1 to 120, and the intensity listed below where applicable. The response records the scenario ID, service, start and expiry, and expected symptoms. Inspect it with `GET /_control/scenarios` and stop it with `DELETE /_control/scenarios/{id}`. Expired scenarios cease automatically. A restart clears a service's active scenario.

| Scenario | Parameters | Observable behavior |
| --- | --- | --- |
| `http_500` | Duration | Business routes return HTTP 500. |
| `latency` | 20–500 ms, optional `latency_position` of `before` or `after` | Delays incoming work or the response. Use `after` with a shorter Order read timeout to emulate a lost payment reply. |
| `unavailable` | Duration | Business requests and readiness return HTTP 503. |
| `database_timeout` | Duration | Business requests return simulated database-timeout HTTP 503. Order recovery pauses if the fault targets Order. |
| `payment_decline` | Payment Service only | New simulated payments record a decline. |
| `dependency_timeout` | Order Service only | Dependency attempts simulate a timeout and schedule retries. |
| `cpu_pressure` | 1–5 ms | One bounded processing delay at a time per service process. |
| `memory_pressure` | 1–4 MiB | One bounded 20 ms allocation at a time per service process. |
| `deployment_regression` | Duration | Business write routes return HTTP 422. |

Liveness stays healthy during simulations. Readiness is HTTP 503 when the local service or database is unavailable, HTTP 200 with `degraded` for other active impairments or unhealthy Order dependencies, and HTTP 200 with `healthy` during normal operation. The control plane does not write scenario metadata into business logs or readiness responses. Restrict the fault token and scenario outputs to test operators.

## Generate traffic

Install `target_app/requirements.txt` into Python 3.11+ or use the existing backend development environment. Run from the repository root:

```powershell
python -m target_app.traffic --rate 15 --concurrency 8 --duration 30 --seed 42
python -m target_app.traffic --rate 20 --burst-multiplier 2 --concurrency 12 --duration 20 --seed 42
python -m target_app.traffic --rate 15 --duration 20 --seed 42 --scenario latency --fault-service product --fault-duration 10 --intensity 250
```

For the third command, export `TARGET_FAULT_TOKEN` to the generator process. The generator seeds a shopper, browses products, registers synthetic customers, schedules mixed-item checkout requests with simulated approvals and declines, and samples order status. The seed governs operation selection and item mix. Each run has its own namespace for data and order IDs. Slow responses cause the generator to skip slots at the concurrency limit. It reports actual request statuses and skipped slots. Loopback is the default, and non-loopback sandbox origins require explicit `--target SERVICE=ORIGIN` and matching `--allow-target ORIGIN` entries.

## Tests and troubleshooting

Run in-process tests using the backend development dependencies:

```powershell
python -m pytest target_app/tests/test_unit.py
```

Run live tests against a disposable Compose project. Export the same variables from the following example into the process that invokes pytest. The live tests restart the Order Service in that project and write synthetic data.

```dotenv
TARGET_TEST_LIVE=1
TARGET_TEST_COMPOSE_PROJECT=opspilot-phase02-check
TARGET_TEST_ENV_FILE=tmp/target-verification.env
TARGET_FAULTS_ENABLED=true
TARGET_ORDER_TIMEOUT_SECONDS=12
TARGET_HTTP_READ_TIMEOUT=0.3
```

Create the test env file with these stack settings and the database password, internal token and fault token. Include the tokens and any port overrides in the pytest process environment as well.

```powershell
docker compose --env-file tmp/target-verification.env -f docker-compose.target.yml -p opspilot-phase02-check up --build -d --wait
python -m pytest target_app/tests/test_integration.py
```

| Symptom | Check |
| --- | --- |
| Service will not start | Check Compose logs for its API and database. Verify the target-only PostgreSQL password. An existing PostgreSQL volume retains its original login. |
| HTTP 401 on inventory or payment | Pass the same internal token configured by Compose. |
| Fault control returns HTTP 404 | Check both `TARGET_ENV=development` and `TARGET_FAULTS_ENABLED=true` on the target service. |
| Checkout stays pending | Check Order logs and dependency readiness. Use the returned request ID or trace ID to correlate the workflow and downstream requests. The worker retries after dependencies recover. |
| Host port is occupied | Change the corresponding `TARGET_*_PORT` value and update any traffic generator or integration test overrides. |

The target is designed for one development API process per service. The fault registry and its limits are per process. Shop user and catalogue endpoints are synthetic localhost demos with no customer authentication. Reservations and payment decisions are retained in the target volumes. The sample uses HTTP trace-context propagation and structured logs without an OTLP exporter in this phase. The generator reproduces workload choices, while response ordering can vary with scheduling and service timing.
