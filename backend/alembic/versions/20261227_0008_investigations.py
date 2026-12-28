"""Tenant-scoped investigation runs and auditable RCA reports."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "investigation_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("report", JSONB, nullable=True),
        sa.Column("evidence", JSONB, nullable=False),
        sa.Column("findings", JSONB, nullable=False),
        sa.Column("knowledge_refs", JSONB, nullable=False),
        sa.Column("usage", JSONB, nullable=False),
        sa.Column("audit_timeline", JSONB, nullable=False),
        sa.Column("error_summary", sa.String(300), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["organization_id", "incident_id"],
            ["incidents.organization_id", "incidents.id"],
            ondelete="CASCADE",
            name="fk_investigation_runs_tenant_incident",
        ),
        sa.UniqueConstraint("organization_id", "id", name="uq_investigation_runs_org_id"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'complete', 'inconclusive', 'failed', 'cancelled')",
            name="ck_investigation_runs_status",
        ),
    )
    op.create_index(
        "ix_investigation_runs_incident",
        "investigation_runs",
        ["organization_id", "incident_id", "created_at"],
    )
    op.create_index(
        "uq_investigation_runs_active",
        "investigation_runs",
        ["organization_id", "incident_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.execute("ALTER TABLE investigation_runs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE investigation_runs FORCE ROW LEVEL SECURITY")
    op.execute("GRANT SELECT, INSERT, UPDATE ON investigation_runs TO opspilot_app")
    op.execute(
        "CREATE POLICY investigation_runs_tenant ON investigation_runs USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid) WITH CHECK (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)"
    )


def downgrade() -> None:
    op.drop_table("investigation_runs")
