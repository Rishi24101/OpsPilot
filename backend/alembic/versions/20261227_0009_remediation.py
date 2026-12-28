"""Tenant-scoped remediation plans and append-only action audit."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "remediation_plans",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        sa.Column("investigation_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("plan_hash", sa.String(64), nullable=False),
        sa.Column("body", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["organization_id", "incident_id"], ["incidents.organization_id", "incidents.id"], ondelete="CASCADE", name="fk_remediation_plan_incident"),
        sa.ForeignKeyConstraint(["organization_id", "investigation_id"], ["investigation_runs.organization_id", "investigation_runs.id"], name="fk_remediation_plan_investigation"),
        sa.UniqueConstraint("organization_id", "id", name="uq_remediation_plans_org_id"),
        sa.UniqueConstraint("organization_id", "incident_id", "idempotency_key", name="uq_remediation_plan_idempotency"),
    )
    op.create_index("ix_remediation_plans_incident", "remediation_plans", ["organization_id", "incident_id", "created_at"])
    op.create_table(
        "remediation_audit",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("incident_id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid()),
        sa.Column("kind", sa.String(48), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("detail", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["organization_id", "plan_id"], ["remediation_plans.organization_id", "remediation_plans.id"], ondelete="CASCADE", name="fk_remediation_audit_plan"),
    )
    op.create_index("ix_remediation_audit_plan", "remediation_audit", ["organization_id", "plan_id", "created_at"])
    for table in ("remediation_plans", "remediation_audit"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY {table}_tenant ON {table} USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid) WITH CHECK (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)")
    op.execute("GRANT SELECT, INSERT, UPDATE ON remediation_plans TO opspilot_app")
    op.execute("GRANT SELECT, INSERT ON remediation_audit TO opspilot_app")


def downgrade() -> None:
    op.drop_table("remediation_audit")
    op.drop_table("remediation_plans")
