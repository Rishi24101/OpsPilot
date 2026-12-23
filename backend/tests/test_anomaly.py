from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import numpy as np
import pytest
from pydantic import ValidationError
from redis import Redis
from sklearn.ensemble import IsolationForest  # type: ignore[import-untyped]

from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.schemas.anomaly import (
    SIGNALS,
    DetectionConfig,
    FeatureWindow,
    ScenarioLabel,
    TrainingRequest,
)
from app.schemas.telemetry import ServiceIdentity, TimeWindow
from app.services.anomaly_detection import assess, baselines
from app.services.anomaly_evaluation import evaluate_model
from app.services.anomaly_features import align, load_features, templates
from app.services.anomaly_lifecycle import Progress, step
from app.services.anomaly_model import Forest, feature_vector, fit
from app.services.telemetry import TelemetryStore
from app.workers import tasks_anomaly

START = datetime(2026, 1, 1, tzinfo=UTC)


def window(sequence: int, *, error: float = 0, coverage: float = 1) -> FeatureWindow:
    values = dict.fromkeys(SIGNALS, 0.01)
    values["error_rate"] = error
    values["request_rate"] = 1 + sequence % 3 / 3
    values["memory_mib"] = 45 + sequence % 4
    return FeatureWindow(end=START + timedelta(minutes=sequence), coverage=coverage, values=values)


async def test_aligned_queries_validate_gaps_and_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    org = uuid4()
    monkeypatch.setenv("TELEMETRY_ORGANIZATION_ID", str(org))
    service = ServiceIdentity(
        id=uuid4(), organization_id=org, name="order", environment="development"
    )
    assert align(START + timedelta(minutes=7, seconds=25), 5) == START + timedelta(minutes=5)
    for minutes in (1, 5, 15):
        query = templates('{service_name="order"}', minutes)
        assert (
            f'sum(rate(opspilot_http_requests_total{{service_name="order"}}[{minutes}m]))'
            == query["request_rate"]
        )
    store = TelemetryStore(MagicMock(), get_settings())
    mock = AsyncMock(
        side_effect=lambda expression, *_: {
            "data": {
                "result": [
                    {
                        "values": [
                            [
                                int((START + timedelta(minutes=1)).timestamp()),
                                "12" if "count_over_time" in expression else "1",
                            ]
                        ]
                    }
                ]
            }
        }
    )
    monkeypatch.setattr(store, "_prometheus_range", mock)
    rows = await load_features(
        store, service, TimeWindow(start=START, end=START + timedelta(minutes=2)), 1
    )
    assert len(rows) == 2 and rows[0].coverage == 1 and rows[1].coverage == 0
    assert rows[1].values["error_rate"] is None
    assert assess(rows[1], {}, DetectionConfig()).state == "unknown"
    with pytest.raises(NotFoundError):
        await load_features(
            store,
            service.model_copy(update={"organization_id": uuid4()}),
            TimeWindow(start=START, end=START + timedelta(minutes=1)),
            1,
        )


def test_statistics_exclude_current_and_future_and_report_rule() -> None:
    rows = [window(index) for index in range(1, 9)]
    outlier = window(9, error=0.55)
    prior = baselines([*rows, outlier, window(10, error=0.9)], outlier, 1, 4)
    assert prior["error_rate"].mean == 0
    decision = assess(outlier, prior, DetectionConfig(criticality="critical"), 0.7, 0.6)
    assert decision.state == "anomaly" and decision.severity == "critical"
    assert "error_rate" in decision.rules and "error_rate" in decision.statistics
    quiet = window(9, error=0.045)
    assert assess(quiet, {}, DetectionConfig()).state == "watch"


def test_numeric_artifact_round_trip_matches_sklearn_scores() -> None:
    rows = [window(index, error=index / 200) for index in range(1, 13)]
    forest, metadata = fit(rows)
    exported = Forest.model_validate_json(forest.model_dump_json())
    probe = [window(14, error=0.4), window(15, error=0.025)]
    sklearn = IsolationForest(n_estimators=48, max_samples=12, random_state=401, n_jobs=1)
    sklearn.fit(np.asarray([feature_vector(row) for row in rows], dtype=np.float32))
    expected = -sklearn.score_samples(
        np.asarray([feature_vector(row) for row in probe], dtype=np.float32)
    )
    assert [exported.score(row) for row in probe] == pytest.approx(expected, rel=1e-6)
    assert metadata["training_windows"] == 12 and exported.schema_version == 1
    payload = exported.model_dump()
    payload["trees"][0][0] = (1, 0.0, 0, 0, 0)
    with pytest.raises(ValidationError):
        Forest.model_validate(payload)
    with pytest.raises(ValueError, match="six"):
        fit(rows[:4])


def test_training_splits_and_holdout_labels_are_separate() -> None:
    rows = [window(index, error=0.8 if index == 10 else 0) for index in range(1, 12)]
    label = ScenarioLabel(
        id=uuid4(),
        service="order",
        category="http_failure",
        start=START + timedelta(minutes=9, seconds=1),
        end=START + timedelta(minutes=9, seconds=50),
        expected_symptoms="HTTP 500",
    )
    request = TrainingRequest(
        start=START,
        training_end=START + timedelta(minutes=6),
        validation_end=START + timedelta(minutes=9),
        end=rows[-1].end,
        scenarios=[label],
    )
    _, _, report = evaluate_model(rows, request, "order", 1, DetectionConfig(persistence=1))
    assert report["model"]["training_windows"] == 6
    assert report["methods"]["combined"]["tp"] == 1
    assert report["methods"]["rules"]["per_scenario"][0]["delay_seconds"] == 59


def test_persistence_recovery_cooldown_and_repeat() -> None:
    config = DetectionConfig()
    bad, clear = assess(window(1, error=0.25), {}, config), assess(window(1), {}, config)
    unknown = assess(window(1, coverage=0), {}, config)
    progress, action = step(
        Progress(), bad, config, 1, START, active=False, seen=False, severity_changed=False
    )
    assert action is None
    progress, action = step(
        progress, bad, config, 1, START, active=False, seen=False, severity_changed=False
    )
    assert action == "new"
    progress, action = step(
        progress, bad, config, 1, START, active=True, seen=True, severity_changed=True
    )
    assert action == "changed_severity"
    progress, _ = step(
        progress, clear, config, 1, START, active=True, seen=True, severity_changed=False
    )
    progress, _ = step(
        progress, unknown, config, 1, START, active=True, seen=True, severity_changed=False
    )
    assert progress.clear_streak == 0
    progress, action = step(
        progress, clear, config, 1, START, active=True, seen=True, severity_changed=False
    )
    assert action is None
    progress, action = step(
        progress, clear, config, 1, START, active=True, seen=True, severity_changed=False
    )
    assert action == "recovered"
    progress, _ = step(
        progress, bad, config, 1, START, active=False, seen=True, severity_changed=False
    )
    progress, action = step(
        progress,
        bad,
        config,
        1,
        START + timedelta(minutes=1),
        active=False,
        seen=True,
        severity_changed=False,
    )
    assert action is None
    _, action = step(
        progress,
        bad,
        config,
        1,
        START + timedelta(minutes=2),
        active=False,
        seen=True,
        severity_changed=False,
    )
    assert action == "repeated"


def test_scheduler_deduplicates_redis_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    org = uuid4()
    monkeypatch.setenv("TELEMETRY_ORGANIZATION_ID", str(org))
    monitor = SimpleNamespace(
        service_id=uuid4(), minutes=1, config={"enabled": True}, last_end=None
    )
    db = MagicMock()
    db.scalars.return_value.all.return_value = [monitor]
    manager = MagicMock()
    manager.__enter__.return_value = db
    monkeypatch.setattr(tasks_anomaly, "get_worker_db_session", lambda **_: manager)
    redis = MagicMock()
    redis.__enter__.return_value = redis
    redis.set.side_effect = [True, None]
    monkeypatch.setattr(Redis, "from_url", lambda *_, **__: redis)
    enqueue = MagicMock()
    monkeypatch.setattr(tasks_anomaly.detect_window, "apply_async", enqueue)
    assert tasks_anomaly.schedule_detection.run() == {"queued": 1}
    assert tasks_anomaly.schedule_detection.run() == {"queued": 0}
    enqueue.assert_called_once()
    assert redis.set.call_args.kwargs == {"nx": True, "ex": 50}
