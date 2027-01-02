"""Deterministic, evidence-grounded RCA ranking and dependency traversal."""

from __future__ import annotations

import re
from collections import deque
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from app.services.investigations import Evidence, RCAReport
from app.services.model_provider import redact

STOPWORDS = frozenset({"from", "with", "that", "this", "service", "failed", "failure", "error", "errors", "incident", "likely"})
PATTERNS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("database_pool", "Database connection pool saturation", ("database", "pool", "connection")),
    ("dependency", "Upstream dependency failure", ("dependency", "gateway", "upstream", "timeout")),
    ("resource", "Resource saturation or memory pressure", ("memory", "cpu", "heap", "saturation")),
    ("deployment", "Recent deployment or configuration regression", ("deployment", "version", "configuration", "rollback")),
    ("payment", "Payment authorization failure", ("payment", "authorization", "decline")),
    ("inventory", "Inventory reservation inconsistency", ("inventory", "reservation", "stock")),
)
NEGATED_FAILURE = re.compile(r"\b(healthy|normal|recovered|successful|no errors|without errors)\b", re.I)


def terms(value: str) -> set[str]:
    return {word for word in re.findall(r"[a-z0-9]+", value.lower()) if len(word) >= 3 and word not in STOPWORDS}


def redact_nested(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [redact_nested(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_nested(item) for key, item in value.items()}
    return value


class TimelineItem(BaseModel):
    at: datetime
    event: str
    source_id: str


class DependencySummary(BaseModel):
    primary_service: str
    upstream: list[str]
    downstream: list[str]
    potential_blast_radius: list[str]
    observed_secondary_services: list[str]
    cascade_paths: list[list[str]]


class ConfidenceFactors(BaseModel):
    evidence_strength: float = Field(ge=0, le=1)
    independent_source_agreement: float = Field(ge=0, le=1)
    temporal_fit: float = Field(ge=0, le=1)
    historical_similarity: float = Field(ge=0, le=1)
    contradiction_penalty: float = Field(ge=0, le=1)


class RankedHypothesis(BaseModel):
    hypothesis_id: str
    description: str
    classification: str = "potential_cause"
    status: str
    supporting_evidence_ids: list[str]
    contradictory_evidence_ids: list[str]
    missing_evidence: list[str]
    confidence_score: float = Field(ge=0, le=1)
    factors: ConfidenceFactors


class RCAAnalysis(BaseModel):
    incident_id: UUID
    investigation_id: UUID
    epistemic_status: str
    timeline: list[TimelineItem]
    dependencies: DependencySummary
    symptoms: list[str]
    findings: list[dict[str, object]]
    hypotheses: list[RankedHypothesis]
    confirmed_root_cause_id: str | None = None
    scoring_note: str = "Scores are interpretable ranking aids, not calibrated probabilities."


def analyze_dependencies(
    primary: str, edges: list[tuple[str, str]], evidence: list[Evidence], *, max_depth: int = 5
) -> DependencySummary:
    """Edges are (consumer, dependency); walk both directions with cycle bounds."""
    upstream_map: dict[str, set[str]] = {}
    downstream_map: dict[str, set[str]] = {}
    names = {primary}
    for consumer, dependency in edges[:500]:
        upstream_map.setdefault(consumer, set()).add(dependency)
        downstream_map.setdefault(dependency, set()).add(consumer)
        names.update((consumer, dependency))

    def walk(graph: dict[str, set[str]]) -> tuple[list[str], list[list[str]]]:
        found: set[str] = set()
        paths: list[list[str]] = []
        queue = deque([(primary, [primary])])
        while queue and len(found) < 100:
            current, path = queue.popleft()
            if len(path) > max_depth:
                continue
            for neighbor in sorted(graph.get(current, ())):
                if neighbor in path or neighbor in found:
                    continue
                found.add(neighbor)
                next_path = [*path, neighbor]
                paths.append(next_path)
                queue.append((neighbor, next_path))
        return sorted(found), paths

    upstream, _ = walk(upstream_map)
    downstream, paths = walk(downstream_map)
    potential = set(downstream)
    for dependency in upstream:
        queue = deque([(dependency, [dependency])])
        visited = {dependency}
        while queue and len(visited) < 100:
            current, path = queue.popleft()
            if len(path) > max_depth:
                continue
            for dependent in sorted(downstream_map.get(current, ())):
                if dependent in visited:
                    continue
                visited.add(dependent)
                if dependent != primary:
                    potential.add(dependent)
                next_path = [*path, dependent]
                paths.append(next_path)
                queue.append((dependent, next_path))
    observed = sorted(name for name in names - {primary} if any(re.search(rf"\b{re.escape(name)}\b", item.summary, re.I) for item in evidence))
    return DependencySummary(primary_service=primary, upstream=upstream, downstream=downstream,
                             potential_blast_radius=sorted(potential), observed_secondary_services=observed,
                             cascade_paths=paths[:100])


def rank_investigation(
    *, incident_id: UUID, investigation_id: UUID, primary_service: str,
    incident_at: datetime, evidence: list[Evidence], report: RCAReport,
    findings: list[dict[str, object]], edges: list[tuple[str, str]],
    historical_summaries: list[str] | None = None,
) -> RCAAnalysis:
    """Revalidate Phase 07 references and rank only observed, cited hypotheses."""
    by_id = {item.evidence_id: item for item in evidence}
    history = [terms(text) for text in (historical_summaries or [])[:20]]
    candidates: list[tuple[str, str, list[str], list[str]]] = []
    for index, hypothesis in enumerate(report.hypotheses[:20], 1):
        supporters = [key for key in hypothesis.supporting_evidence_ids if key in by_id]
        contradictions = [key for key in hypothesis.contradicting_evidence_ids if key in by_id]
        if supporters:
            candidates.append((f"reported-{index}", redact(hypothesis.description), supporters, contradictions))
    for key, description, keywords in PATTERNS:
        supporters = [item.evidence_id for item in evidence
                      if not NEGATED_FAILURE.search(item.summary)
                      and terms(item.summary) & set(keywords)
                      and (key != "inventory" or terms(item.summary) & {"reservation", "stock"})
                      and (key != "payment" or terms(item.summary) & {"authorization", "decline"})]
        if len(supporters) < 1:
            continue
        if any(len(terms(description) & terms(existing[1])) >= 2 for existing in candidates):
            continue
        candidates.append((key, description, supporters[:20], []))
    ranked: list[RankedHypothesis] = []
    for hypothesis_id, description, supporters, contradictions in candidates[:20]:
        cited = [by_id[key] for key in supporters]
        opposed = [by_id[key] for key in contradictions]
        strength = sum(item.confidence for item in cited) / len(cited)
        sources = {"PROMETHEUS" if item.source == "ANOMALY" else item.source for item in cited}
        agreement = min(1.0, len(sources) / 2)
        minutes = min(abs((item.observed_at - incident_at).total_seconds()) / 60 for item in cited)
        temporal = max(0.0, 1 - minutes / 30)
        candidate_terms = terms(description)
        similarity = max((len(candidate_terms & prior) / len(candidate_terms | prior) for prior in history if candidate_terms | prior), default=0.0)
        penalty = min(1.0, sum(item.confidence for item in opposed) / max(1, len(cited) + len(opposed)))
        score = max(0.0, min(1.0, 0.35 * strength + 0.25 * agreement + 0.2 * temporal + 0.2 * similarity - 0.35 * penalty))
        missing = []
        if len(sources) < 2:
            missing.append("A second independent telemetry source")
        if not any(item.source == "DEPLOYMENT" for item in evidence):
            missing.append("Deployment change history")
        if not any(item.source == "TEMPO" for item in evidence):
            missing.append("Trace corroboration")
        verified = (hypothesis_id.startswith("reported-") and report.status == "VERIFIED" and report.root_cause is not None
                    and len(terms(report.root_cause) & candidate_terms) >= min(2, len(candidate_terms))
                    and len(sources) >= 2 and not opposed and score >= 0.7)
        ranked.append(RankedHypothesis(
            hypothesis_id=hypothesis_id, description=description,
            status="VERIFIED" if verified else "PROVISIONAL", supporting_evidence_ids=supporters,
            contradictory_evidence_ids=contradictions, missing_evidence=missing,
            confidence_score=round(score, 4),
            factors=ConfidenceFactors(evidence_strength=round(strength, 4), independent_source_agreement=agreement,
                                      temporal_fit=round(temporal, 4), historical_similarity=round(similarity, 4),
                                      contradiction_penalty=round(penalty, 4)),
        ))
    ranked.sort(key=lambda row: row.confidence_score, reverse=True)
    confirmed = next((row.hypothesis_id for row in ranked if row.status == "VERIFIED"), None)
    timeline = [TimelineItem(at=item.observed_at, event=redact(item.summary), source_id=item.evidence_id) for item in evidence]
    timeline.sort(key=lambda item: item.at)
    dependencies = analyze_dependencies(primary_service, edges, evidence)
    return RCAAnalysis(
        incident_id=incident_id, investigation_id=investigation_id,
        epistemic_status="VERIFIED" if confirmed else "PROVISIONAL" if ranked else "INCONCLUSIVE",
        timeline=timeline[:500], dependencies=dependencies,
        symptoms=[redact(fact.description) for fact in report.observed_facts],
        findings=redact_nested(findings[:500]),
        hypotheses=ranked, confirmed_root_cause_id=confirmed,
    )
