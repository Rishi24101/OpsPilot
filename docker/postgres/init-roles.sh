#!/bin/sh
# OpsPilot PostgreSQL Role Initialization
# Creates the restricted application runtime role (NOBYPASSRLS) used by FastAPI
# and Celery workers, separate from the migration/schema owner user.
set -e

if [ "$POSTGRES_APP_USER" = "$POSTGRES_USER" ]; then
    echo 'Use distinct PostgreSQL migration and application roles.' >&2
    exit 1
fi

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'EOSQL'
    \getenv app_user POSTGRES_APP_USER
    \getenv app_password POSTGRES_APP_PASSWORD
    \getenv owner POSTGRES_USER

    SELECT CASE WHEN EXISTS (SELECT FROM pg_roles WHERE rolname = :'app_user')
        THEN 'ALTER' ELSE 'CREATE' END ||
        format(' ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS',
               :'app_user', :'app_password') \gexec

    SELECT 'CREATE ROLE opspilot_app NOLOGIN NOBYPASSRLS'
    WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'opspilot_app') \gexec

    SELECT format('GRANT opspilot_app TO %I', :'app_user')
    WHERE :'app_user' <> 'opspilot_app' \gexec

    SELECT format('CREATE DATABASE opspilot_test OWNER %I', :'owner')
    WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'opspilot_test') \gexec
EOSQL
