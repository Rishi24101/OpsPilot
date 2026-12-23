"""Create tenant-scoped anomaly detection tables and policies."""

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def scope(primary_key: bool = False) -> tuple[sa.Column[Any], ...]:
    return (
        sa.Column("organization_id", sa.Uuid(), primary_key=primary_key, nullable=False),
        sa.Column("service_id", sa.Uuid(), primary_key=primary_key, nullable=False),
        sa.Column("minutes", sa.Integer(), primary_key=primary_key, nullable=False),
    )


def reference() -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["organization_id", "service_id"],
        ["telemetry_services.organization_id", "telemetry_services.id"],
        ondelete="CASCADE",
    )


def timestamp(name: str, *, nullable: bool = False) -> sa.Column[Any]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "anomaly_monitors",
        *scope(True),
        sa.Column("config", JSONB, nullable=False),
        timestamp("last_end", nullable=True),
        timestamp("cooldown_until", nullable=True),
        sa.Column("anomaly_streak", sa.Integer(), nullable=False),
        sa.Column("clear_streak", sa.Integer(), nullable=False),
        reference(),
        sa.CheckConstraint("minutes IN (1, 5, 15)", name="interval"),
    )
    op.create_table(
        "anomaly_models",
        sa.Column("id", sa.Uuid(), primary_key=True),
        *scope(),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("requested", JSONB, nullable=False),
        sa.Column("artifact", JSONB),
        sa.Column("evaluation", JSONB),
        sa.Column("threshold", sa.Float()),
        sa.Column("error", sa.String(80)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        timestamp("started_at", nullable=True),
        timestamp("finished_at", nullable=True),
        reference(),
        sa.CheckConstraint("minutes IN (1, 5, 15)", name="interval"),
        sa.CheckConstraint("status IN ('queued','running','succeeded','failed')", name="status"),
        sa.UniqueConstraint(
            "organization_id", "service_id", "minutes", "id", name="uq_anomaly_models_scope_id"
        ),
    )
    op.create_table(
        "anomaly_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        *scope(),
        sa.Column("fingerprint", sa.Uuid(), nullable=False),
        *(
            timestamp(name)
            for name in ("detected_at", "window_start", "window_end", "last_seen_at")
        ),
        timestamp("recovered_at", nullable=True),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("transition", sa.String(24), nullable=False),
        sa.Column("method", sa.String(32), nullable=False),
        sa.Column("occurrences", sa.Integer(), nullable=False),
        *(
            sa.Column(name, JSONB, nullable=False)
            for name in ("snapshot", "violations", "evidence")
        ),
        sa.Column("score", sa.Float()),
        sa.Column("model_version", sa.Uuid()),
        reference(),
        sa.CheckConstraint("minutes IN (1, 5, 15)", name="interval"),
        sa.UniqueConstraint("organization_id", "id", name="uq_anomaly_events_org_id"),
        sa.UniqueConstraint("organization_id", "fingerprint", name="uq_anomaly_events_fingerprint"),
        sa.ForeignKeyConstraint(
            ["organization_id", "service_id", "minutes", "model_version"],
            [
                "anomaly_models.organization_id",
                "anomaly_models.service_id",
                "anomaly_models.minutes",
                "anomaly_models.id",
            ],
            name="fk_anomaly_events_tenant_model",
        ),
    )
    op.create_index(
        "ix_anomaly_models_service_interval",
        "anomaly_models",
        ["organization_id", "service_id", "minutes", "created_at"],
    )
    op.create_index(
        "ix_anomaly_events_service_time",
        "anomaly_events",
        ["organization_id", "service_id", "detected_at"],
    )
    for table, name, predicate in (
        ("anomaly_models", "uq_anomaly_models_pending", "status IN ('queued','running')"),
        ("anomaly_events", "uq_anomaly_events_active", "recovered_at IS NULL"),
    ):
        op.create_index(
            name,
            table,
            ["organization_id", "service_id", "minutes"],
            unique=True,
            postgresql_where=sa.text(predicate),
        )
    for table in ("anomaly_monitors", "anomaly_models", "anomaly_events"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO opspilot_app")
        op.execute(
            f"CREATE POLICY {table}_tenant ON {table} USING "
            "(organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
        )


def downgrade() -> None:
    for table in ("anomaly_events", "anomaly_models", "anomaly_monitors"):
        op.drop_table(table)
