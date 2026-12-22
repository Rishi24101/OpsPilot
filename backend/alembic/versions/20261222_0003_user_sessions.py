"""Persist tenant-bound refresh sessions and constrain email lookup to reads."""

import sqlalchemy as sa

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TENANT_FILTER = "organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid"
EMAIL_FILTER = "email = NULLIF(lower(btrim(current_setting('app.auth_lookup_email', true))), '')"


def upgrade() -> None:
    op.create_table(
        "user_sessions",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("token_digest", sa.String(64), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("organization_id", "token_digest"),
        sa.ForeignKeyConstraint(
            ["organization_id", "user_id"],
            ["users.organization_id", "users.id"],
            name="fk_user_sessions_tenant_user",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_user_sessions_org_user", "user_sessions", ["organization_id", "user_id"])
    op.execute("GRANT SELECT, INSERT, DELETE ON user_sessions TO opspilot_app")
    op.execute("ALTER TABLE user_sessions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE user_sessions FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY user_sessions_tenant ON user_sessions USING ({TENANT_FILTER})")
    op.execute(f"ALTER POLICY users_tenant_isolation ON users USING ({TENANT_FILTER})")
    op.execute(f"CREATE POLICY users_login_lookup ON users FOR SELECT USING ({EMAIL_FILTER})")


def downgrade() -> None:
    op.execute("DROP POLICY users_login_lookup ON users")
    op.execute(
        f"ALTER POLICY users_tenant_isolation ON users USING ({TENANT_FILTER} OR {EMAIL_FILTER})"
    )
    op.drop_table("user_sessions")
