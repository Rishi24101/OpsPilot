# Anomaly detection

OpsPilot evaluates completed Prometheus windows for a registered service. The detector combines deterministic limits, statistics from prior windows, and an optional Isolation Forest. PostgreSQL stores service-specific policies, model versions, and anomaly episodes. Redis coordinates dispatch, and dedicated Celery workers handle detection and training. The HTTP API queues training and returns a model version immediately.

```mermaid
flowchart LR
    Prometheus --> Features["Closed UTC feature windows"]
    Beat --> Redis --> Detection["Detection worker"]
    Redis --> Training["Training worker"]
    Features --> Detection
    Features --> Training
    Training --> Models["Versioned forest and evaluation in PostgreSQL"]
    Models --> Detection
    Detection --> Events["Tenant-scoped anomaly episodes"]
    Events --> API["OpsPilot API"]
```

## Enable detection

Start the independent observability, core telemetry and instrumented target stacks using the [observability guide](observability.md). The core telemetry overlay starts one scheduler, an `anomaly_queue` worker and an `anomaly_training` worker. It uses the same local organization and service mapping as telemetry queries. Schedule only one Beat instance per deployment.

Enroll the monitored service using the telemetry API. Under `/api/v1/anomalies/services/{service_id}`, a caller with service management permission can enable a monitor using `PUT /configuration?minutes=1`:

```json
{
  "enabled": true,
  "criticality": "critical",
  "persistence": 2,
  "recovery_windows": 2,
  "cooldown_windows": 2
}
```

Use a bearer access token. Each registered service and environment has its own policy for each interval of one, five or fifteen minutes. The default policy is disabled. The local observability lab currently registers services under one organization and the development environment. All anomaly tables enforce PostgreSQL row-level security and composite tenant foreign keys. Readers need the service-read permission.

| Request relative to the service URL | Result |
| --- | --- |
| `GET /configuration?minutes=5` | Policy for the selected interval |
| `GET /events?minutes=5&state=active` | Recent episodes, bounded to 200 per request |
| `GET /events/{event_id}` | Evidence, decision, score, lifecycle and recovery timestamp |
| `POST /models?minutes=1` | Queues a training job and returns its version UUID |
| `GET /models?minutes=1` | Model history and status |
| `GET /models/{model_id}` | Version, schema and operating threshold |
| `GET /models/{model_id}/evaluation` | Holdout evaluation and per-scenario outcomes |

## Feature schema and decisions

| Feature | Units and calculation |
| --- | --- |
| `request_rate`, `error_rate` | Requests per second and fraction with HTTP 5xx |
| `mean_latency`, `p95_latency`, `p99_latency` | Seconds from the duration sum/count and histogram buckets |
| `cpu`, `memory_mib` | Average CPU fraction of one core and resident memory in MiB |
| `database_utilization` | Average checked-out connections divided by pool capacity |
| `timeout_rate` | Dependency timeouts per second |
| `order_failure_rate`, `payment_failure_rate` | Terminal business failures per second |

The query layer evaluates trailing windows at UTC boundaries with a 12-second scrape grace period. Prometheus computes counter rates before aggregation so individual series resets are handled. Known failure counters initialize at zero. The HTTP error fraction can use a zero numerator when the service is reporting traffic and its lazy error series has never emitted. Missing traffic, non-finite values, incomplete features, or fewer than half the expected CPU observations leave the window unknown. Unknown windows cannot confirm recovery. [Prometheus query functions](https://prometheus.io/docs/prometheus/latest/querying/functions/)

The statistical baseline uses at most twelve prior usable windows and requires at least four by default. It stores the mean, standard deviation, quartiles, and change from that baseline. Each statistical signal needs two of a Z-score, an interquartile-range breach, and a relative deviation, with a feature-specific minimum change. The detector considers both directions for request rate and rising values for other signals.

A window is a candidate when a static limit is crossed, two features show statistical deviations, or an Isolation Forest outlier has statistical corroboration. High HTTP error rates, multiple breached limits, and service criticality influence suggested severity. Model scores rank isolation and do not represent probabilities. The default policy requires two consecutive candidate windows. The same episode records continued evidence or a severity change. Recovery requires two clear windows below hysteresis thresholds. A new episode after cooldown is marked as repeated.

An event carries the tenant and service IDs, model version, measurements, rule evidence, first detection time, latest evidence window and recovery state. A fingerprint derived from the tenant, service, interval and opening window makes replay idempotent. PostgreSQL serializes each monitor under a row lock and permits one active episode per monitor. Redis dispatch keys reduce repeated jobs, while completed window boundaries prevent duplicate persistence if deliveries are retried. Workers have finite task timeouts. Transient failures have bounded retries, and a scheduler sweep marks stale training jobs as failed.

## Train and evaluate

Submit aligned, timezone-aware boundaries for a completed period. Training requires six usable normal windows, validation requires two, and the holdout needs at least one complete window. Use a longer, representative baseline for operational use. The request may include a separate `scenarios` array of ID, service, category, start, end and expected symptoms for labelled evaluation. Training and validation exclude overlapping labelled windows. Labels and scenario IDs are kept out of the feature vector.

```json
{
  "start": "2026-12-23T09:00:00Z",
  "training_end": "2026-12-23T10:00:00Z",
  "validation_end": "2026-12-23T10:15:00Z",
  "end": "2026-12-23T10:30:00Z",
  "scenarios": []
}
```

The model fits a reproducible 48-tree scikit-learn Isolation Forest on complete vectors. All sampling uses a fixed seed. The default cutoff is the normal validation score’s 95th percentile bounded to the supported calibration range. An operator can choose an explicit `ml_threshold` in the policy. Each successful Celery training run records its version UUID, feature schema, package version, threshold and evaluation. Worker-generated artifacts store validated numeric tree topology and leaf corrections in PostgreSQL. Inference loads the latest successful version and traverses those trees without executing serialized code. [Scikit-learn Isolation Forest](https://scikit-learn.org/1.6/modules/generated/sklearn.ensemble.IsolationForest.html)

### Reproduce the lab benchmark

Use the existing target traffic generator and the [authenticated fault controls](target-app.md#failure-scenarios). For a fresh experiment, enable development fault controls and run the collector script from the repository root:

```powershell
python -m target_app.anomaly_scenarios --manifest tmp/anomaly-scenarios.json --seed 401
```

The run uses eight normal training windows, three normal validation windows, one normal holdout window, and eight controlled scenarios in the test period. The collector writes their actual start and stop times to the manifest. Set `TARGET_FAULT_TOKEN` for the collection process. For capture, set `TELEMETRY_ORGANIZATION_ID` and `OBS_GRAFANA_PASSWORD`, then run from `backend`:

```powershell
python -m app.services.anomaly_benchmark capture --manifest ../tmp/anomaly-scenarios.json --output ../tmp/anomaly-samples.json
python -m app.services.anomaly_benchmark replay --manifest ../docs/examples/anomaly-scenarios.json --samples ../docs/examples/anomaly-samples.json --output ../tmp/anomaly-evaluation.json
```

The checked-in [feature snapshot](examples/anomaly-samples.json) and [scenario manifest](examples/anomaly-scenarios.json) let you replay the [measured report](examples/anomaly-evaluation.json). Replay compares static rules, rolling statistics, Isolation Forest and combined detection on the same holdout. It uses one window of persistence so the one-minute scenarios can be scored. Alert delay is measured from scenario start to the end of the first alerting window. The report provides confusion counts, rates, per-scenario estimates and measured inference latency. Undefined rates are null and dropped observations are counted as unknown. Runtime latency can vary by machine.

The holdout contains 36 service windows, eight of which overlap a labelled fault for the targeted service. Combined inference took 0.039–0.066 ms at p95 across the four services, measured after features were extracted. The fitted Isolation Forest thresholds ranged from 0.561 to 0.600.

| Method | Precision | Recall | F1 | False-positive rate |
| --- | ---: | ---: | ---: | ---: |
| Static rules | 35.0% | 87.5% | 0.500 | 46.4% |
| Rolling statistics | 40.0% | 75.0% | 0.522 | 32.1% |
| Isolation Forest | 27.3% | 37.5% | 0.316 | 28.6% |
| Combined | 31.8% | 87.5% | 0.467 | 53.6% |

The combined detector added false positives without improving recall over static rules in this run. The labels cover the directly targeted service, so downstream symptoms may count as false positives. Short resource-pressure experiments may be missed at a five-second scrape cadence. The holdout is too short to estimate production false-positive rates or verify the two-hour clean-baseline target.

For live API, scheduler, and training verification, run `target_app/tests/test_anomaly_integration.py` with `ANOMALY_TEST_LIVE=1`, `ANOMALY_TEST_MANIFEST` pointing to the finished capture, and the same local test ports and tenant tokens used by the observability tests.
