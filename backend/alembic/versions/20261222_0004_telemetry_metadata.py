"""Store tenant-bound telemetry service and deployment metadata."""

import sqlalchemy as sa

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "telemetry_services",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(32), nullable=False),
        sa.Column("environment", sa.String(32), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("organization_id", "id", name="uq_telemetry_services_org_id"),
        sa.UniqueConstraint(
            "organization_id", "name", "environment", name="uq_telemetry_services_identity"
        ),
    )
    op.create_table(
        "telemetry_deployments",
        sa.Column("organization_id", sa.Uuid(), primary_key=True),
        sa.Column("service_id", sa.Uuid(), primary_key=True),
        sa.Column("event_id", sa.Uuid(), primary_key=True),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("deployed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id", "service_id"],
            ["telemetry_services.organization_id", "telemetry_services.id"],
            name="fk_telemetry_deployments_tenant_service",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "ix_telemetry_deployments_service_time",
        "telemetry_deployments",
        ["organization_id", "service_id", "deployed_at"],
    )
    for table in ("telemetry_services", "telemetry_deployments"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"GRANT SELECT, INSERT ON {table} TO opspilot_app")
        op.execute(
            f"""CREATE POLICY {table}_tenant ON {table}
            USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)"""
        )


def downgrade() -> None:
    op.drop_table("telemetry_deployments")
    op.drop_table("telemetry_services")
