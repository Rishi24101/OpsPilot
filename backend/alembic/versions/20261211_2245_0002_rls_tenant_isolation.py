"""rls_tenant_isolation

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-11 22:45:00.000000

Enables and forces PostgreSQL Row-Level Security (RLS) on ``organizations`` and
``users``, provisions the restricted ``opspilot_app`` database role
(``NOBYPASSRLS``), and enforces strict default-deny isolation when tenant
context (``app.current_org_id``) is absent or mismatched.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Ensure restricted application role exists with NOBYPASSRLS (no password
    #    embedded in migration; Docker init script or DBA sets LOGIN credentials).
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'opspilot_app') THEN
                CREATE ROLE opspilot_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
            ELSE
                ALTER ROLE opspilot_app NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
            END IF;
        END
        $$;
        """)

    op.execute("GRANT USAGE ON SCHEMA public TO opspilot_app;")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE organizations, users TO opspilot_app;"
    )

    # 2. Enable and FORCE Row-Level Security (even table owners obey RLS).
    op.execute("ALTER TABLE organizations ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE organizations FORCE ROW LEVEL SECURITY;")

    op.execute("ALTER TABLE users ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE users FORCE ROW LEVEL SECURITY;")

    # 3. Organization isolation policy: fail closed when app.current_org_id is unset.
    op.execute("""
        CREATE POLICY organizations_tenant_isolation ON organizations
            USING (
                id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
            )
            WITH CHECK (
                id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
            );
        """)

    # 4. User isolation policy:
    #    - Normal reads/writes must match transaction-local app.current_org_id.
    #    - Pre-auth single-email lookup (login & duplicate check) may ONLY match the
    #      exact row equal to transaction-local app.auth_lookup_email.
    op.execute("""
        CREATE POLICY users_tenant_isolation ON users
            USING (
                organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
                OR (
                    NULLIF(current_setting('app.auth_lookup_email', true), '') IS NOT NULL
                    AND email = lower(btrim(current_setting('app.auth_lookup_email', true)))
                )
            )
            WITH CHECK (
                organization_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
            );
        """)


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS users_tenant_isolation ON users;")
    op.execute("DROP POLICY IF EXISTS organizations_tenant_isolation ON organizations;")

    op.execute("ALTER TABLE users NO FORCE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE users DISABLE ROW LEVEL SECURITY;")

    op.execute("ALTER TABLE organizations NO FORCE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE organizations DISABLE ROW LEVEL SECURITY;")

    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'opspilot_app') THEN
                REVOKE ALL PRIVILEGES ON TABLE organizations, users FROM opspilot_app;
                REVOKE USAGE ON SCHEMA public FROM opspilot_app;
            END IF;
        END
        $$;
        """)
