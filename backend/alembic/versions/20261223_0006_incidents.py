"""Service registry metadata and tenant-scoped incident management."""

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def column(name: str, type_: sa.types.TypeEngine[Any], nullable: bool = False) -> sa.Column[Any]:
    return sa.Column(name, type_, nullable=nullable)


def tenant_fk(
    table: str, field: str, target: str = "id", cascade: bool = False
) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["organization_id", field],
        [f"{table}.organization_id", f"{table}.{target}"],
        ondelete="CASCADE" if cascade else None,
        name=f"fk_{table}_{field}",
    )


def upgrade() -> None:
    for name, type_, default in (
        ("description", sa.Text(), ""),
        ("criticality", sa.String(16), "medium"),
        ("health", sa.String(16), "unknown"),
        ("active", sa.Boolean(), "true"),
    ):
        op.add_column(
            "telemetry_services",
            sa.Column(
                name,
                type_,
                nullable=False,
                server_default=sa.text(f"'{default}'" if name != "active" else "true"),
            ),
        )
    op.add_column("telemetry_services", column("owner", sa.String(120), True))
    op.add_column("telemetry_services", column("deployment_version", sa.String(64), True))

    op.create_table(
        "service_dependencies",
        column("organization_id", sa.Uuid(), False),
        column("service_id", sa.Uuid(), False),
        column("depends_on_id", sa.Uuid(), False),
        sa.PrimaryKeyConstraint("organization_id", "service_id", "depends_on_id"),
        tenant_fk("telemetry_services", "service_id", cascade=True),
        tenant_fk("telemetry_services", "depends_on_id", cascade=True),
    )
    op.create_table(
        "incidents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        column("organization_id", sa.Uuid()),
        column("service_id", sa.Uuid()),
        column("title", sa.String(200)),
        column("description", sa.Text()),
        column("severity", sa.String(2)),
        column("status", sa.String(24)),
        column("fingerprint", sa.Uuid()),
        column("assigned_user_id", sa.Uuid(), True),
        column("first_observed_at", sa.DateTime(timezone=True)),
        column("last_observed_at", sa.DateTime(timezone=True)),
        column("resolved_at", sa.DateTime(timezone=True), True),
        column("resolution_summary", sa.Text(), True),
        column("version", sa.Integer()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        tenant_fk("telemetry_services", "service_id"),
        tenant_fk("users", "assigned_user_id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_incidents_org_id"),
        sa.UniqueConstraint("organization_id", "fingerprint", name="uq_incidents_fingerprint"),
    )
    op.create_index("ix_incidents_list", "incidents", ["organization_id", "status", "created_at"])
    op.create_table(
        "incident_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        column("organization_id", sa.Uuid()),
        column("incident_id", sa.Uuid()),
        column("anomaly_id", sa.Uuid(), True),
        column("observed_at", sa.DateTime(timezone=True)),
        column("explanation", sa.Text()),
        column("evidence", JSONB),
        tenant_fk("incidents", "incident_id", cascade=True),
        tenant_fk("anomaly_events", "anomaly_id"),
        sa.UniqueConstraint("organization_id", "anomaly_id", name="uq_incident_events_anomaly"),
    )
    op.create_index(
        "ix_incident_events_incident",
        "incident_events",
        ["organization_id", "incident_id", "observed_at"],
    )
    op.create_table(
        "incident_history",
        sa.Column("id", sa.Uuid(), primary_key=True),
        column("organization_id", sa.Uuid()),
        column("incident_id", sa.Uuid()),
        column("actor_id", sa.Uuid(), True),
        column("kind", sa.String(32)),
        column("detail", JSONB),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        tenant_fk("incidents", "incident_id", cascade=True),
        tenant_fk("users", "actor_id"),
    )
    op.create_index(
        "ix_incident_history_time",
        "incident_history",
        ["organization_id", "incident_id", "created_at"],
    )
    op.create_table(
        "incident_comments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        column("organization_id", sa.Uuid()),
        column("incident_id", sa.Uuid()),
        column("author_id", sa.Uuid()),
        column("body", sa.Text()),
        column("internal", sa.Boolean()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        tenant_fk("incidents", "incident_id", cascade=True),
        tenant_fk("users", "author_id"),
    )
    op.create_table(
        "incident_correlations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        column("organization_id", sa.Uuid()),
        column("incident_id", sa.Uuid()),
        column("related_id", sa.Uuid()),
        column("explanation", sa.Text()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        tenant_fk("incidents", "incident_id", cascade=True),
        tenant_fk("incidents", "related_id", cascade=True),
        sa.UniqueConstraint(
            "organization_id", "incident_id", "related_id", name="uq_incident_correlation"
        ),
    )
    op.create_table(
        "incident_notifications",
        sa.Column("id", sa.Uuid(), primary_key=True),
        column("organization_id", sa.Uuid()),
        column("incident_id", sa.Uuid()),
        column("kind", sa.String(32)),
        column("detail", JSONB),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        column("delivered_at", sa.DateTime(timezone=True), True),
        tenant_fk("incidents", "incident_id", cascade=True),
    )
    op.create_index(
        "ix_incident_notifications_pending",
        "incident_notifications",
        ["organization_id", "delivered_at"],
    )
    for table in (
        "service_dependencies",
        "incidents",
        "incident_events",
        "incident_history",
        "incident_comments",
        "incident_correlations",
        "incident_notifications",
    ):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"GRANT SELECT, INSERT, UPDATE ON {table} TO opspilot_app"
            if table in ("incidents", "service_dependencies", "incident_notifications")
            else f"GRANT SELECT, INSERT ON {table} TO opspilot_app"
        )
        op.execute(
            f"CREATE POLICY {table}_tenant ON {table} USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
        )


def downgrade() -> None:
    for table in (
        "incident_notifications",
        "incident_correlations",
        "incident_comments",
        "incident_history",
        "incident_events",
        "incidents",
        "service_dependencies",
    ):
        op.drop_table(table)
    for name in ("deployment_version", "owner", "active", "health", "criticality", "description"):
        op.drop_column("telemetry_services", name)
