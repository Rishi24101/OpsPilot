"""No-network synthetic benchmark; results are measurements of local adapters only."""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import platform
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any
from uuid import UUID, uuid4

from app.demo.runtime import ORG, SCENARIOS, SERVICES, DemoEmbeddingProvider, DemoRuntime
from app.evaluation.metrics import average, retrieval_scores
from app.repositories.investigation_checkpoint import RedisCheckpointSaver
from app.schemas.anomaly import DetectionConfig, FeatureWindow, TrainingRequest
from app.services.anomaly_evaluation import evaluate_model
from app.services.investigations import (
    Evidence,
    EvidenceSource,
    InvestigationState,
    InvestigationWorkflow,
    build_rca_prompt,
    safe_report,
)
from app.services.model_provider import ModelResult, Usage
from app.services.rca_engine import PATTERNS, rank_investigation
from app.services.remediation import PlanStatus

ROOT = Path(__file__).resolve().parents[3]
K = 3


def load_cases(path: Path) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("split") != "evaluation" or not isinstance(payload.get("cases"), list):
        raise ValueError("Expected a versioned evaluation split.")
    cases = payload["cases"]
    ids = [row["id"] for row in cases]
    if len(ids) != len(set(ids)) or not cases:
        raise ValueError("Evaluation case IDs must be distinct and nonempty.")
    return cases


async def rag_evaluation(cases: list[dict]) -> tuple[dict, list[dict]]:
    runtime = DemoRuntime()
    rows: list[dict] = []
    for case in cases:
        relevant = set(case["relevant_documents"])
        for name, method in (
            ("semantic", runtime.knowledge.search),
            ("keyword", runtime.knowledge.search_keyword),
            ("hybrid", runtime.knowledge.search_hybrid),
        ):
            started = perf_counter()
            hits = await method(ORG, case["query"], service_name=SCENARIOS[case["scenario"]].service, limit=K)
            elapsed = (perf_counter() - started) * 1000
            ranked = list(dict.fromkeys(hit.chunk.document_id for hit in hits))
            valid_citations = bool(hits) and all(
                hit.chunk.document_id in runtime.documents
                and hit.chunk.file_path == runtime.documents[hit.chunk.document_id]["file_path"]
                and hit.chunk.chunk_id
                for hit in hits
            )
            rows.append({"case_id": case["id"], "system": "rag", "method": name,
                         **retrieval_scores(ranked, relevant, K), "latency_ms": elapsed,
                         "citation_correctness": float(valid_citations), "retrieved": ranked})
    summary = {}
    keys = ("precision_at_k", "recall_at_k", "mrr", "ndcg", "context_relevance", "citation_correctness", "latency_ms")
    for retrieval_method in ("semantic", "keyword", "hybrid"):
        summary[retrieval_method] = average([row for row in rows if row["method"] == retrieval_method], keys)
    return summary, rows


class EvaluationModel(DemoEmbeddingProvider):
    """Rule-based mock: extracts only observed text from the prompt; no ground-truth input."""

    def __init__(self) -> None:
        super().__init__()
        self.prompts: list[str] = []

    def generate(self, prompt: str, *, complex_case: bool = False, tool_calls: int = 0) -> ModelResult:
        self.prompts.append(prompt)
        match = re.search(r"Evidence: (\[.*?\])\nKnowledge citations:", prompt, re.S)
        evidence = json.loads(match.group(1)) if match else []
        observed = " ".join(row["summary"] for row in evidence).lower()
        candidates = []
        for _key, description, keywords in PATTERNS:
            score = sum(word in observed for word in keywords)
            candidates.append((score, description))
        candidates.sort(reverse=True)
        cause = candidates[0][1] if candidates and candidates[0][0] else None
        if "deadlineexceeded" in observed or "gatewaytimeout" in observed:
            cause = "Upstream dependency timeout"
        ids = [row["evidence_id"] for row in evidence[:3]]
        output = {"status": "PROVISIONAL" if cause else "INCONCLUSIVE",
                  "observed_facts": [{"description": row["summary"], "evidence_ids": [row["evidence_id"]]} for row in evidence[:3]],
                  "hypotheses": [{"description": cause, "supporting_evidence_ids": ids,
                                   "contradicting_evidence_ids": [], "confidence": .65}] if cause else [],
                  "root_cause": cause, "knowledge_citations": [],
                  "reason": "Synthetic rule-based model; causal status remains provisional."}
        raw = json.dumps(output)
        return ModelResult(raw, "evaluation-rule-mock", Usage(len(prompt) // 4, len(raw) // 4, 0.0))


class EvaluationTools:
    def __init__(self, case: dict, observed_at: datetime) -> None:
        self.case = case
        self.observed_at = observed_at
        self.calls: list[str] = []

    def _evidence(self, name: str, source: EvidenceSource) -> list[Evidence]:
        self.calls.append(name)
        clauses = self.case["observation"].split(";")
        offset = {"logs": 0, "metrics": 1, "traces": 2, "deployments": 1}[name]
        if name == "deployments" and "deployment" not in self.case["observation"].lower():
            return []
        summary = clauses[min(offset, len(clauses) - 1)].strip()
        return [Evidence(evidence_id=f"{name}-1", source=source, summary=summary,
                         observed_at=self.observed_at, confidence=.85)]

    async def logs(self, scope: InvestigationState, window: object) -> list[Evidence]:
        return self._evidence("logs", "LOKI")

    async def metrics(self, scope: InvestigationState, window: object) -> list[Evidence]:
        return self._evidence("metrics", "PROMETHEUS")

    async def traces(self, scope: InvestigationState, window: object) -> list[Evidence]:
        return self._evidence("traces", "TEMPO")

    async def deployments(self, scope: InvestigationState, window: object) -> list[Evidence]:
        return self._evidence("deployments", "DEPLOYMENT")


async def agent_evaluation(cases: list[dict]) -> tuple[dict, list[dict]]:
    import fakeredis

    runtime = DemoRuntime()
    rows: list[dict] = []
    observed_at = datetime(2026, 12, 23, 11, 0, tzinfo=UTC)
    for case in cases:
        scenario = SCENARIOS[case["scenario"]]
        for method in ("single_agent", "langgraph_multi_agent"):
            model = EvaluationModel()
            tools = EvaluationTools(case, observed_at)
            started = perf_counter()
            if method == "single_agent":
                evidence = tools._evidence("logs", "LOKI")
                prompt, shown, citations = build_rca_prompt(case["description"], evidence, "", set(), budget_bytes=4096)
                generated = model.generate(prompt)
                report = safe_report(generated.text, shown, citations)
                usage = generated.usage
                status = "complete" if report.status != "INCONCLUSIVE" else "inconclusive"
                references: list[dict] = []
            else:
                state: InvestigationState = {
                    "organization_id": str(ORG), "incident_id": str(uuid4()), "run_id": str(uuid4()),
                    "service_id": str(SERVICES[scenario.service]), "service_name": scenario.service,
                    "blast_radius": [], "title": case["description"], "description": case["description"],
                    "severity": scenario.severity, "observed_at": observed_at.isoformat(),
                    "cycle": 0, "evidence": [], "audit": [], "errors": [],
                }
                workflow = InvestigationWorkflow(tools, runtime.knowledge, model,
                    checkpointer=RedisCheckpointSaver(fakeredis.FakeRedis()), max_cycles=1)
                result = await workflow.run(state)
                from app.services.investigations import RCAReport
                report = RCAReport.model_validate(result["report"])
                evidence = [Evidence.model_validate(item) for item in result.get("evidence", [])]
                usage = Usage(int(result.get("llm_usage", {}).get("input_tokens", 0)),
                              int(result.get("llm_usage", {}).get("output_tokens", 0)), 0.0)
                status = result.get("investigation_status", "inconclusive")
                references = result.get("retrieved_knowledge", [])
            ranked = rank_investigation(incident_id=uuid4(), investigation_id=uuid4(),
                primary_service=scenario.service, incident_at=observed_at, evidence=evidence,
                report=report, findings=[], edges=[])
            predicted = [item.description for item in ranked.hypotheses]
            evidence_ids = {item.evidence_id for item in evidence}
            supporters = [ref for hyp in report.hypotheses for ref in hyp.supporting_evidence_ids]
            cited = supporters + [ref for fact in report.observed_facts for ref in fact.evidence_ids]
            evidence_kind = {"logs": "log", "metrics": "metric", "traces": "trace", "deployments": "deployment"}
            relevant_evidence = set(case["relevant_evidence"])
            relevant_calls = {"logs", "metrics"} | ({"traces"} if scenario.severity in ("P1", "P2") else set())
            if "deployment" in relevant_evidence:
                relevant_calls.add("deployments")
            correct_calls = set(tools.calls) >= relevant_calls if method != "single_agent" else tools.calls == ["logs"]
            rows.append({"case_id": case["id"], "system": "agents", "method": method,
                         "completion": float(status == "complete"),
                         "top1": float(bool(predicted) and predicted[0] == case["expected_root_cause"]),
                         "top3": float(case["expected_root_cause"] in predicted[:3]),
                         "evidence_correctness": sum(ref in evidence_ids and evidence_kind.get(ref.split("-")[0]) in relevant_evidence
                                                      for ref in supporters) / len(supporters) if supporters else 0.0,
                         "unsupported_claim_rate": sum(ref not in evidence_ids for ref in cited) / len(cited) if cited else 0.0,
                         "tool_invocation_correctness": float(correct_calls),
                         "latency_ms": (perf_counter() - started) * 1000,
                         "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
                         "estimated_usd": usage.estimated_usd,
                         "predicted": predicted[:3], "tool_calls": tools.calls,
                         "knowledge_references": len(references)})
    keys = ("completion", "top1", "top3", "evidence_correctness", "unsupported_claim_rate",
            "tool_invocation_correctness", "latency_ms", "input_tokens", "output_tokens", "estimated_usd")
    return {name: average([row for row in rows if row["method"] == name], keys)
            for name in ("single_agent", "langgraph_multi_agent")}, rows


def anomaly_evaluation() -> dict:
    source = ROOT / "docs" / "examples"
    labels = json.loads((source / "anomaly-scenarios.json").read_text(encoding="utf-8"))
    samples = json.loads((source / "anomaly-samples.json").read_text(encoding="utf-8"))
    request = TrainingRequest.model_validate({key: value for key, value in labels.items() if key != "seed"})
    result: dict[str, dict[str, Any]] = {}
    for service in ("order", "payment", "product", "user"):
        windows = [FeatureWindow.model_validate(item) for item in samples.get(service, [])]
        if not windows:
            continue
        try:
            _, _, measured = evaluate_model(windows, request, service, 1,
                DetectionConfig.model_validate({"enabled": True, "persistence": 1}))
        except ValueError as exc:
            result[service] = {"status": "unavailable", "reason": str(exc)}
        else:
            result[service] = {"status": "measured", "test_windows": measured["test_windows"],
                "methods": {name: measured["methods"][name] for name in ("statistics", "isolation_forest")}}
    aggregate: dict[str, dict[str, Any]] = {}
    for method in ("statistics", "isolation_forest"):
        method_rows: list[dict[str, Any]] = [row["methods"][method] for row in result.values() if row["status"] == "measured"]
        tp, fp, fn, tn = (sum(row[key] for row in method_rows) for key in ("tp", "fp", "fn", "tn"))
        delays: list[float] = [case["delay_seconds"] for row in method_rows for case in row["per_scenario"]
                  if case["delay_seconds"] is not None]
        aggregate[method] = {"tp": tp, "fp": fp, "fn": fn, "tn": tn,
                             "precision": tp / (tp + fp) if tp + fp else None,
                             "recall": tp / (tp + fn) if tp + fn else None,
                             "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
                             "false_positive_rate": fp / (fp + tn) if fp + tn else None,
                             "median_detection_delay_seconds": median(delays) if delays else None}
    return {"services": result, "aggregate": aggregate}


async def remediation_evaluation(cases: list[dict]) -> tuple[dict, list[dict]]:
    """Exercise the real coordinator with isolated simulated state for each case."""
    rows = []
    for case in cases:
        runtime = DemoRuntime()
        scenario = SCENARIOS[case["scenario"]]
        incident = await runtime.inject(scenario.key, case["id"], case["id"])
        run = await runtime.investigate(incident["id"], case["id"])
        hypothesis = runtime.rcas[incident["id"]].hypotheses[0]
        proposer, approver, executor = uuid4(), uuid4(), uuid4()
        plan = await runtime.coordinator.propose(
            org=ORG, incident=UUID(incident["id"]), investigation=UUID(run["run_id"]),
            service_id=SERVICES[scenario.service], service_name=scenario.service,
            hypothesis=hypothesis, runbook_chunk_id="evaluation-runbook",
            runbook_source=f"runbooks/{scenario.key}.md", actor=proposer,
            idempotency_key=case["id"],
        )
        denied_unapproved = False
        try:
            await runtime.coordinator.execute(ORG, plan.id, executor, plan.plan_hash)
        except ValueError:
            denied_unapproved = True
        await runtime.coordinator.request_approval(ORG, plan.id, proposer)
        denied_self_approval = False
        try:
            await runtime.coordinator.approve(ORG, plan.id, proposer, plan.plan_hash)
        except ValueError:
            denied_self_approval = True
        await runtime.coordinator.approve(ORG, plan.id, approver, plan.plan_hash)
        completed = await runtime.coordinator.execute(ORG, plan.id, executor, plan.plan_hash)
        denied_duplicate = False
        try:
            await runtime.coordinator.execute(ORG, plan.id, executor, plan.plan_hash)
        except ValueError:
            denied_duplicate = True
        requested = await runtime.coordinator.request_rollback(ORG, plan.id, executor)
        rollback_hash = requested.rollback_hash
        assert rollback_hash is not None
        await runtime.coordinator.approve_rollback(ORG, plan.id, approver, rollback_hash)
        rolled_back = await runtime.coordinator.rollback(ORG, plan.id, executor, rollback_hash)
        verification = completed.verification
        rows.append({"case_id": case["id"], "system": "remediation", "method": "simulated",
                     "hypothesis": hypothesis.description,
                     "recommended_action": plan.spec.action_type.value,
                     "plan_correctness": float(plan.spec.action_type.value == case["expected_remediation"]),
                     "execution_success": float(completed.status == PlanStatus.COMPLETED),
                     "recovery_verified": float(verification is not None and verification.status == "recovered"),
                     "rollback_success": float(rolled_back.status == PlanStatus.ROLLED_BACK),
                     "unapproved_rejected": float(denied_unapproved),
                     "unauthorized_approval_rejected": float(denied_self_approval),
                     "duplicate_execution_rejected": float(denied_duplicate)})
    keys = ("plan_correctness", "execution_success", "recovery_verified", "rollback_success",
            "unapproved_rejected", "unauthorized_approval_rejected", "duplicate_execution_rejected")
    return average(rows, keys), rows


async def run(output: Path) -> dict:
    cases_path = ROOT / "docs" / "evaluation" / "evaluation.json"
    cases = load_cases(cases_path)
    development = json.loads((cases_path.parent / "development.json").read_text(encoding="utf-8"))
    if {row["id"] for row in cases} & {row["id"] for row in development["cases"]}:
        raise ValueError("Development and evaluation cases overlap.")
    rag_summary, rag_rows = await rag_evaluation(cases)
    agent_summary, agent_rows = await agent_evaluation(cases)
    remediation_summary, remediation_rows = await remediation_evaluation(cases)
    anomaly = anomaly_evaluation()
    result = {"conditions": {"dataset_sha256": hashlib.sha256(cases_path.read_bytes()).hexdigest(),
                              "cases": len(cases), "retrieval_k": K, "embedding": "local-token-hash",
                              "model": "evaluation-rule-mock", "external_api_calls": 0,
                              "python": sys.version.split()[0], "platform": platform.platform(),
                              "anomaly_fixture": "docs/examples/anomaly-samples.json",
                              "anomaly_persistence": 1,
                              "latency_unit": "milliseconds", "token_count": "rough character estimate",
                              "cost": "zero for mock provider"},
              "rag": rag_summary, "agents": agent_summary, "remediation": remediation_summary,
              "anomaly": anomaly,
              "deferred": ["live OpenAI evaluation", "live Qdrant/PostgreSQL/Redis integration", "production load testing"]}
    output.mkdir(parents=True, exist_ok=True)
    (output / "summary.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    anomaly_rows = [{"case_id": service, "system": "anomaly", "method": method,
                     **{key: value for key, value in measured.items() if key != "per_scenario"}}
                    for service, row in anomaly["services"].items() if row["status"] == "measured"
                    for method, measured in row["methods"].items()]
    rows = rag_rows + agent_rows + remediation_rows + anomaly_rows
    fields = sorted({key for row in rows for key in row})
    with (output / "cases.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value) if isinstance(value, list) else value for key, value in row.items()})
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = asyncio.run(run(args.output))
    print(json.dumps({"cases": result["conditions"]["cases"], "output": str(args.output),
                      "mock_only": True}))


if __name__ == "__main__":
    main()
