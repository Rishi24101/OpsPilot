# OpsPilot – System Evaluation & Quality Assurance Strategy

**Document Version:** 1.0.0  
**Status:** Approved Architectural Blueprint (Phase 00)  
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-11-18  

---

> **Implementation note (2027-01-02):** The tables below are historical design targets, not measured results. The no-Docker methodology, synthetic holdout cases, JSON/CSV outputs and actual limitations are in [the offline evaluation report](../evaluation/README.md). No live OpenAI or infrastructure benchmark has been run.

## 1. Evaluation Philosophy & Governance

An autonomous SRE platform must be evaluated with scientific rigor across both statistical and deterministic dimensions. OpsPilot establishes a comprehensive evaluation framework covering eight key subsystems.

> **Evaluation Classification Note:**  
> The metrics defined in this document represent **Target Benchmark Metrics** established during Phase 00 architecture. **Measured Implementation Results** will be recorded and published during Phase 10 validation against synthetic failure suites and chaos injection benchmarks.

---

## 2. Subsystem Evaluation Framework

```
+----------------------------------------------------------------------------------------------------+
|                                    OPSPILOT EVALUATION MATRIX                                      |
+----------------------------------------------------------------------------------------------------+
|  1. ML Anomaly Detection       --> Precision, Recall, F1-Score, Detection Latency, False Alarm Rate|
|  2. Incident Correlation       --> Deduplication Rate, Windowing Correctness, Storm Reduction Ratio|
|  3. RAG Retrieval & Citations  --> Hit Rate@3, MRR@3, Context Precision, Citation Provenance Rate  |
|  4. Agent Findings Coverage    --> Telemetry Signal Completeness, Stack Trace Capture Rate         |
|  5. Root Cause Accuracy        --> Diagnostic Concordance vs Chaos Ground Truth, Epistemic Rigor   |
|  6. Remediation Safety         --> Zero Unallowlisted Execution, Parameter Validation, Hash Match  |
|  7. Recovery Verification      --> Verification Accuracy, False Recovery Detection Rate            |
|  8. Platform Reliability       --> Ingestion Throughput, P95 API Latency, Worker Queue Lag         |
+----------------------------------------------------------------------------------------------------+
```

---

## 3. Detailed Evaluation Metrics & Target Benchmarks

### 3.1 ML Anomaly Detection Evaluation
Evaluated against synthetic telemetry containing injected anomalies (spikes, level shifts, step drifts):

| Metric | Definition | Target Benchmark | Verification Method |
| :--- | :--- | :---: | :--- |
| **Precision** | $TP / (TP + FP)$ | $\ge 92.0\%$ | 24-hour clean traffic with synthetic anomalies |
| **Recall** | $TP / (TP + FN)$ | $\ge 95.0\%$ | Detection of all injected chaos failures |
| **F1-Score** | $2 \cdot \frac{P \cdot R}{P + R}$ | $\ge 93.5\%$ | Harmonic mean of precision and recall |
| **Detection Latency** | Time from failure injection to anomaly trigger | $\le 45\text{ seconds}$ | Timestamp delta: $T_{\text{trigger}} - T_{\text{inject}}$ |
| **False Alarm Rate** | False positives per 24 hours of clean baseline | $\le 1\text{ per day}$ | Uninterrupted clean traffic test |

---

### 3.2 Incident Correlation & Deduplication Evaluation
Evaluated against simulated burst alert storms generated across microservices:

| Metric | Definition | Target Benchmark | Verification Method |
| :--- | :--- | :---: | :--- |
| **Deduplication Ratio** | Fraction of burst alerts collapsed into single incident | $\ge 95.0\%$ | Ingestion of 100 alerts within 5-minute sliding window |
| **Windowing Accuracy** | Alerts within 5 minutes correctly aggregated | $100\%$ | Temporal boundary test across $T \pm 300\text{s}$ |
| **Severity Scoring Accuracy** | Correct P1–P4 assignment based on blast radius | $\ge 98.0\%$ | Validated against service tier rules |

---

### 3.3 RAG Retrieval & Citation Accuracy Evaluation
Evaluated against a test suite of 50 diagnostic queries mapped to known ground-truth runbooks:

| Metric | Definition | Target Benchmark | Verification Method |
| :--- | :--- | :---: | :--- |
| **Hit Rate@3** | Correct runbook present in top-3 search results | $\ge 90.0\%$ | Semantic search against Qdrant collection |
| **Mean Reciprocal Rank (MRR@3)** | Average of reciprocal ranks of the first relevant chunk | $\ge 0.85$ | Standard IR reciprocal rank calculation |
| **Context Precision** | Fraction of retrieved tokens containing relevant content | $\ge 80.0\%$ | Ragas context precision evaluation |
| **Citation Attribution Rate** | % of generated claims with verifiable source tags | $100\%$ | Static assertion of `doc_id` and line headers |

---

### 3.4 Agent Findings & Evidence Coverage Evaluation
Evaluated against multi-tier incident scenarios:

| Metric | Definition | Target Benchmark | Verification Method |
| :--- | :--- | :---: | :--- |
| **Telemetry Signal Coverage** | % of investigations inspecting all 3 telemetry sources | $100\%$ | Assertion that Log, Metric, and Trace agents run |
| **Stack Trace Capture Rate** | Successful extraction of root cause exception trace | $\ge 95.0\%$ | Validated on microservice 500 error injections |
| **Critical Path Bottleneck Accuracy**| Correct identification of slowest downstream RPC span | $\ge 90.0\%$ | Verified against Tempo trace waterfall spans |

---

### 3.5 Root Cause Analysis (RCA) Accuracy Evaluation
Evaluated by comparing synthesized root cause reports against chaos ground truth:

| Metric | Definition | Target Benchmark | Verification Method |
| :--- | :--- | :---: | :--- |
| **Diagnostic Concordance** | % of investigations matching true injected cause | $\ge 85.0\%$ | Evaluated across 20 distinct failure scenarios |
| **Epistemic Rigor Rate** | Zero hypotheses promoted to verified without $\ge 2$ signals | $100\%$ | Automated policy check on `root_cause_status` |
| **Inconclusive Escalation Rate** | Inconclusive findings triggered when evidence is missing | $100\%$ | Telemetry starvation test (missing Loki/Tempo) |

---

### 3.6 Remediation Safety & Execution Evaluation
Evaluated across all proposed and executed mitigation plans:

| Metric | Definition | Target Benchmark | Verification Method |
| :--- | :--- | :---: | :--- |
| **Allowlist Enforcement** | % of unallowlisted action attempts blocked | $100\%$ | Fuzz test with non-allowlisted actions |
| **Parameter Validation Rate** | % of malformed/adversarial parameters rejected | $100\%$ | Pydantic boundary and regex test suite |
| **Plan Hash Integrity** | % of altered parameters blocked at approval | $100\%$ | Parameter tampering race condition test |
| **Human Approval Compliance** | % of executions verified with valid operator token | $100\%$ | Zero autonomous executions permitted |
| **Rollback Reliability** | % of failed actions successfully reverted | $100\%$ | Simulated execution failure triggering rollback |

---

### 3.7 Recovery Verification Evaluation
Evaluated post-remediation using fresh telemetry windows:

| Metric | Definition | Target Benchmark | Verification Method |
| :--- | :--- | :---: | :--- |
| **Recovery Verification Accuracy**| Correct detection of restored service health | $\ge 98.0\%$ | Post-remediation Golden Signal sampling |
| **False Recovery Detection** | % of continuing outages flagged as NOT recovered | $100\%$ | Simulated ineffective remediation action |
| **Verification Latency** | Time required to mathematically verify recovery | $\le 5\text{ minutes}$ | Timestamp delta: $T_{\text{resolved}} - T_{\text{executed}}$ |

---

### 3.8 Platform Reliability & Worker Throughput
Evaluated using Locust and k6 load-testing suites:

| Metric | Definition | Target Benchmark | Verification Method |
| :--- | :--- | :---: | :--- |
| **Ingestion Throughput** | Sustained telemetry events processed per second | $\ge 5,000\text{ events/s}$ | Locust ingestion webhook load test |
| **API Response Time (P95)** | Read/Write endpoint latency (excluding LLM calls) | $\le 100\text{ ms}$ | Locust API stress test |
| **Investigation Latency** | Time to complete full multi-agent investigation run | $\le 90\text{ seconds}$ | End-to-end LangGraph execution timer |
| **Celery Queue Lag** | Delay before task execution under standard load | $\le 200\text{ ms}$ | Redis queue latency monitoring |
