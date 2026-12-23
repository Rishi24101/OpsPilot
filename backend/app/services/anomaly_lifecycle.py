"""Episode state transitions, independent of the transactional repository."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from app.schemas.anomaly import DetectionConfig, Minutes
from app.services.anomaly_detection import Decision


@dataclass(frozen=True)
class Progress:
    anomaly_streak: int = 0
    clear_streak: int = 0
    cooldown_until: datetime | None = None


def step(
    progress: Progress,
    decision: Decision,
    config: DetectionConfig,
    minutes: Minutes,
    end: datetime,
    *,
    active: bool,
    seen: bool,
    severity_changed: bool,
) -> tuple[Progress, str | None]:
    bad = progress.anomaly_streak + 1 if decision.state == "anomaly" else 0
    clear = progress.clear_streak + 1 if decision.state == "clear" and active else 0
    next_state = Progress(bad, clear, progress.cooldown_until)
    if active and clear >= config.recovery_windows:
        return (
            Progress(cooldown_until=end + timedelta(minutes=minutes * config.cooldown_windows)),
            "recovered",
        )
    if active and bad:
        return next_state, "changed_severity" if severity_changed else "continuing"
    if (
        not active
        and bad >= config.persistence
        and (progress.cooldown_until is None or end >= progress.cooldown_until)
    ):
        return next_state, "repeated" if seen else "new"
    return next_state, None
