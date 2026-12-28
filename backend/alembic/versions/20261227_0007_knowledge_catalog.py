"""Versioned tenant knowledge catalog with row-level isolation."""

import sqlalchemy as sa

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_records",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.String(128), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("file_path", sa.String(512), nullable=False),
        sa.Column("doc_type", sa.String(32), nullable=False),
        sa.Column("service_names", sa.Text(), nullable=False),
        sa.Column("environment", sa.String(64), nullable=False),
        sa.Column("incident_category", sa.String(64), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("redacted_content", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("indexed_at", sa.DateTime(timezone=True)),
        sa.Column("error", sa.String(500)),
        sa.UniqueConstraint("organization_id", "document_id", "version", name="uq_knowledge_version"),
    )
    op.create_index("ix_knowledge_current", "knowledge_records", ["organization_id", "document_id", "is_current"])
    op.create_index("ix_knowledge_hash", "knowledge_records", ["organization_id", "content_hash"])
    op.create_index("uq_knowledge_active_hash", "knowledge_records", ["organization_id", "content_hash"], unique=True, postgresql_where=sa.text("is_current"))
    op.create_index("uq_knowledge_active_document", "knowledge_records", ["organization_id", "document_id"], unique=True, postgresql_where=sa.text("is_current"))
    op.execute("ALTER TABLE knowledge_records ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE knowledge_records FORCE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY knowledge_tenant ON knowledge_records USING (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid) WITH CHECK (organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON knowledge_records TO opspilot_app")


def downgrade() -> None:
    op.drop_table("knowledge_records")
