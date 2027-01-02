# Offline evaluation method and results

Run from the repository root using the existing D-drive virtual environment:

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONPATH = 'backend'
.\.venv\Scripts\python.exe -m app.evaluation.runner --output docs/evaluation/results
```

The runner reads the version-controlled `evaluation.json` holdout and rejects overlapping IDs in `development.json`. It writes measured aggregate JSON and per-case CSV under `results/`. It makes no network calls. The corpus is the eight fictional runbooks seeded by `DemoRuntime`; embeddings are 64-dimensional local token hashes. The synthetic observations include unusually direct failure cues, and seeded runbook titles identify scenarios. These scores are an offline regression signal and cannot estimate production accuracy. Development and evaluation cases have different descriptions and IDs but share failure categories and runbooks.

## Measures

- **Retrieval:** The same eight queries, service filter and K=3 are used for semantic, BM25 keyword and hybrid retrieval. Precision@3 divides relevant returned documents by three; recall divides by the relevant document count. MRR and nDCG use document IDs after deduplication. Context relevance is the fraction of returned documents marked relevant. Citation correctness checks that each returned document ID, source path and chunk ID resolve to the indexed corpus. It does not judge whether a generated claim is semantically supported.
- **Agents:** The single-agent baseline receives only a log observation and calls the same rule-based mock model once. The multi-agent path runs the actual LangGraph `InvestigationWorkflow` with local log, metric, trace and deployment tools, in-memory knowledge and fake Redis checkpoints. Both are scored against injected causes. Evidence correctness is the fraction of hypothesis support IDs that both resolve to collected evidence and match the case's labelled relevant evidence kinds. Unsupported claim rate counts invalid references, not all possible factual errors. Tool invocation correctness checks the expected tool set. Token counts are rough `characters / 4` estimates; API cost is zero because no OpenAI call occurs.
- **Anomaly detection:** The existing labelled telemetry fixture in `docs/examples/` is chronologically split into training, validation and holdout windows. The production statistical detector and trained Isolation Forest are replayed with persistence one. Per-service confusion matrices, precision, recall, F1, false positive rate and median detection delay are recorded. Small, one-minute windows make latency coarse; an undetected failure has no delay value.
- **Remediation:** Each evaluation case uses the actual RCA ranker, allowlisted plan coordinator and simulated action provider. The run checks plan type, approved execution, recovery, rollback, preapproval rejection, self-approval rejection and duplicate execution rejection. API role checks are covered by API tests; the coordinator has no role identity store.

## Latest local measurements

The committed [aggregate JSON](results/summary.json) and [per-case CSV](results/cases.csv) contain measured values and exact case failures. On the eight synthetic RAG cases, all three modes achieved recall@3 of 1.0; keyword MRR was 1.0 and semantic/hybrid MRR was 0.9375. Precision@3 was 0.3333 because the corpus labels only one relevant document per query. The mocked single-agent and LangGraph paths both had top-1 and top-3 accuracy of 0.875; the multi-agent path added latency and had 0.625 evidence relevance under the narrow case labels. All eight simulated remediation plans matched the labelled action after the RCA and action-registry fixes. The anomaly fixture showed weaker results, including zero Isolation Forest recall on payment, product and user holdout failures. These are measured limitations, not target claims.

Latency values depend on local machine load and are recorded from `perf_counter` in the output. They exclude network and production infrastructure. Live OpenAI evaluation, Qdrant/PostgreSQL/Redis integration, production load testing and dependency vulnerability checks requiring a live advisory feed remain unverified. A future evaluation should add blinded incidents, larger independently authored documents, confidence intervals, and real provider runs under an explicit API budget.
