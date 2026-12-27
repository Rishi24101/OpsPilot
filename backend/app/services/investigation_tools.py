"""Production investigation tools over existing tenant-scoped telemetry adapters."""

from __future__ import annotations

import asyncio
import math
from collections import Counter
from datetime import datetime
from typing import cast
from uuid import UUID, uuid5

from sqlalchemy import select

from app.models.anomaly import AnomalyEvent
from app.models.incident import Incident, ServiceDependency
from app.models.telemetry import TelemetryDeployment, TelemetryService
from app.schemas.telemetry import MetricName, ServiceIdentity, ServiceName, TimeWindow
from app.services.investigations import Evidence, EvidenceSource, InvestigationState
from app.services.model_provider import redact
from app.services.telemetry import telemetry_store
from app.workers.db import get_worker_db_session

EVIDENCE_NAMESPACE = UUID("098a8592-02f7-42e3-b66f-0cbe2f2800ef")


def identity(scope: InvestigationState) -> ServiceIdentity:
    if scope.get("environment", "development") != "development":
        raise ValueError("Telemetry adapter is not configured for this service environment.")
    return ServiceIdentity(
        id=UUID(scope["service_id"]),
        organization_id=UUID(scope["organization_id"]),
        name=cast(ServiceName, scope["service_name"]),
        environment="development",
    )


def item(
    scope: InvestigationState,
    source: EvidenceSource,
    key: str,
    summary: str,
    timestamp: datetime,
    confidence: float,
) -> Evidence:
    evidence_id = str(
        uuid5(
            EVIDENCE_NAMESPACE, f"{scope['organization_id']}:{scope['incident_id']}:{source}:{key}"
        )
    )
    return Evidence(
        evidence_id=evidence_id,
        source=source,
        summary=redact(summary)[:500],
        observed_at=timestamp,
        confidence=confidence,
    )


class ProductionInvestigationTools:
    async def incident_details(self, scope: InvestigationState) -> dict[str, str]:
        """Read only the selected incident within the authenticated tenant."""
        def load() -> dict[str, str]:
            org = UUID(scope["organization_id"])
            with get_worker_db_session(organization_id=org) as db:
                row = db.scalar(select(Incident).where(Incident.organization_id == org, Incident.id == UUID(scope["incident_id"])))
                if row is None:
                    raise ValueError("Incident is unavailable to this tenant.")
                return {"incident_id": str(row.id), "title": redact(row.title), "description": redact(row.description), "severity": row.severity, "status": row.status}
        return await asyncio.to_thread(load)

    async def topology(self, scope: InvestigationState) -> list[str]:
        """Read the service's tenant-scoped direct dependencies."""
        def load() -> list[str]:
            org, service_id = UUID(scope["organization_id"]), UUID(scope["service_id"])
            with get_worker_db_session(organization_id=org) as db:
                links = db.scalars(select(ServiceDependency).where(ServiceDependency.organization_id == org, ServiceDependency.service_id == service_id).limit(50)).all()
                ids = [link.depends_on_id for link in links]
                if not ids:
                    return []
                rows = db.scalars(select(TelemetryService).where(TelemetryService.organization_id == org, TelemetryService.id.in_(ids))).all()
                return sorted(row.name for row in rows)
        return await asyncio.to_thread(load)

    async def historical_incidents(self, scope: InvestigationState) -> list[dict[str, str]]:
        """Read resolved incidents for the affected service, with safe source IDs."""
        def load() -> list[dict[str, str]]:
            org, service_id = UUID(scope["organization_id"]), UUID(scope["service_id"])
            with get_worker_db_session(organization_id=org) as db:
                rows = db.scalars(select(Incident).where(Incident.organization_id == org, Incident.service_id == service_id, Incident.id != UUID(scope["incident_id"]), Incident.status.in_(("RESOLVED", "CLOSED"))).order_by(Incident.created_at.desc()).limit(5)).all()
                return [{"source_id": f"incident:{row.id}", "source_reference": f"incident:{row.id}", "summary": redact(f"{row.title}: {row.resolution_summary or ''}")[:500]} for row in rows]
        return await asyncio.to_thread(load)

    async def logs(self, scope: InvestigationState, window: TimeWindow) -> list[Evidence]:
        service = identity(scope)
        async with telemetry_store() as store:
            logs = await store.logs(service, window, limit=100, mode="errors")
        groups = Counter(
            (entry.error_type or "unknown", entry.route, entry.deployment_version) for entry in logs
        )
        evidence = [
            item(
                scope,
                "LOKI",
                f"{error}:{route}:{version}",
                f"{count} {error} errors on {route} in version {version}; correlated request IDs: {len({entry.request_id for entry in logs if entry.error_type == error and entry.route == route and entry.request_id})}; first seen {min(entry.timestamp for entry in logs if (entry.error_type or 'unknown', entry.route, entry.deployment_version) == (error, route, version)).isoformat()}.",
                max(
                    entry.timestamp
                    for entry in logs
                    if (entry.error_type or "unknown", entry.route, entry.deployment_version)
                    == (error, route, version)
                ),
                min(1.0, 0.5 + count / 20),
            )
            for (error, route, version), count in groups.most_common(10)
        ]
        if logs:
            buckets = Counter(entry.timestamp.replace(second=0, microsecond=0) for entry in logs)
            peak_at, peak = max(buckets.items(), key=lambda pair: pair[1])
            window_minutes = max(1, (window.end - window.start).total_seconds() / 60)
            sampled_average = len(logs) / window_minutes
            unusual = peak >= 3 and peak >= 2 * sampled_average
            qualifier = "above twice the sampled window average" if unusual else "within the sampled window"
            evidence.append(item(scope, "LOKI", "error_frequency", f"Peak error frequency was {peak} sampled errors during minute {peak_at.isoformat()}, {qualifier}; {len(logs)} errors scanned.", peak_at, 0.8))
        return evidence

    async def metrics(self, scope: InvestigationState, window: TimeWindow) -> list[Evidence]:
        service = identity(scope)
        names = (
            MetricName.CPU,
            MetricName.MEMORY,
            MetricName.REQUESTS,
            MetricName.ERROR_RATE,
            MetricName.P95,
            MetricName.P99,
            MetricName.DATABASE_UTILIZATION,
            MetricName.THROUGHPUT,
            MetricName.DEPENDENCY_P95,
            MetricName.ACTIVE_REQUESTS,
        )
        async with telemetry_store() as store:
            results = await asyncio.gather(
                *(store.metrics(service, name, window) for name in names), return_exceptions=True
            )
        if all(isinstance(result, BaseException) for result in results):
            raise RuntimeError("All metric queries failed.")
        evidence: list[Evidence] = []
        for result in results:
            if isinstance(result, BaseException):
                continue
            samples = [
                sample
                for series in result.series
                for sample in series.samples
                if sample.value is not None and math.isfinite(sample.value)
            ]
            if not samples:
                continue
            latest = max(samples, key=lambda sample: sample.timestamp)
            earliest = min(samples, key=lambda sample: sample.timestamp)
            values = [sample.value for sample in samples if sample.value is not None]
            peak = max(values)
            average = sum(values) / len(values)
            change = cast(float, latest.value) - cast(float, earliest.value)
            evidence.append(
                item(
                    scope,
                    "PROMETHEUS",
                    result.metric.value,
                    f"{result.metric.value} measured {latest.value:.4g} at {latest.timestamp.isoformat()}; sampled peak {peak:.4g}, average {average:.4g}, change {change:+.4g}.",
                    latest.timestamp,
                    0.85,
                )
            )
        def anomaly_rows() -> list[Evidence]:
            org, service_id = UUID(scope["organization_id"]), UUID(scope["service_id"])
            with get_worker_db_session(organization_id=org) as db:
                rows = db.scalars(select(AnomalyEvent).where(AnomalyEvent.organization_id == org, AnomalyEvent.service_id == service_id, AnomalyEvent.detected_at.between(window.start, window.end)).order_by(AnomalyEvent.detected_at.desc()).limit(10)).all()
                return [item(scope, "ANOMALY", str(row.id), f"Anomaly {row.method} marked {row.severity}; signals: {', '.join(row.violations[:5])}.", row.detected_at, 0.7) for row in rows]
        try:
            evidence.extend(await asyncio.to_thread(anomaly_rows))
        except Exception:
            if not evidence:
                raise
        return evidence

    async def traces(self, scope: InvestigationState, window: TimeWindow) -> list[Evidence]:
        service = identity(scope)
        async with telemetry_store() as store:
            trace_ids = await store.search_trace_ids(service, window, limit=5)
            traces = []
            for trace_id in trace_ids:
                # trace() validates every resource's tenant and environment tags.
                traces.append(await store.trace(service, trace_id, window))
        evidence = []
        for trace in traces:
            failing = [span for span in trace.spans if span.status not in ("UNSET", "OK", "0", "1")]
            slow = sorted(trace.spans, key=lambda span: span.duration_ms, reverse=True)[:1]
            by_span = {span.span_id: span for span in trace.spans}
            for span in (failing or slow)[:3]:
                parent = by_span.get(span.parent_span_id) if span.parent_span_id else None
                upstream = f" downstream of {parent.service}" if parent else ""
                evidence.append(
                    item(
                        scope,
                        "TEMPO",
                        f"{trace.trace_id}:{span.span_id}",
                        f"Trace {trace.trace_id} span {span.operation} in {span.service}{upstream} took {span.duration_ms:.1f} ms with status {span.status}.",
                        span.started_at,
                        0.8,
                    )
                )
        return evidence

    async def deployments(self, scope: InvestigationState, window: TimeWindow) -> list[Evidence]:
        def load() -> list[Evidence]:
            org, service_id = UUID(scope["organization_id"]), UUID(scope["service_id"])
            with get_worker_db_session(organization_id=org) as db:
                rows = db.scalars(
                    select(TelemetryDeployment)
                    .where(
                        TelemetryDeployment.organization_id == org,
                        TelemetryDeployment.service_id == service_id,
                        TelemetryDeployment.deployed_at.between(window.start, window.end),
                    )
                    .order_by(TelemetryDeployment.deployed_at.desc())
                    .limit(20)
                ).all()
                return [
                    item(
                        scope,
                        "DEPLOYMENT",
                        str(row.event_id),
                        f"Version {row.version} deployed at {row.deployed_at.isoformat()}.",
                        row.deployed_at,
                        0.9,
                    )
                    for row in rows
                ]

        return await asyncio.to_thread(load)
