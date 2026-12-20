-- =============================================================================
-- MaintAI v2.1 — One-Time Runtime Role Setup (app_runtime)
-- =============================================================================
-- Run this script as the database owner (e.g., neondb_owner / postgres) ONCE
-- per environment/branch (main, dev, test) BEFORE running FastAPI.
--
-- Usage with psql (password read from env / variable, NEVER committed):
--   psql "$MIGRATION_DATABASE_URL" -v app_runtime_password="$APP_RUNTIME_PASSWORD" -f scripts/setup_db_role.sql
--
-- Note:
--   - app_runtime has NOBYPASSRLS, NOSUPERUSER, NOCREATEDB, NOCREATEROLE.
--   - Table, sequence, and SECURITY DEFINER function grants are applied inside
--     Alembic migrations so schema changes stay version-controlled.
-- =============================================================================

\set ON_ERROR_STOP on

\if :{?app_runtime_password}
\else
  \echo 'ERROR: Pass -v app_runtime_password=<secret>'
  \quit 1
\endif

-- psql does not interpolate :'var' inside dollar-quoted DO $$ blocks; pass via session GUC.
SELECT set_config('maintai.app_runtime_password', :'app_runtime_password', false);

DO $$
DECLARE
    v_pwd text := current_setting('maintai.app_runtime_password');
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
        EXECUTE format(
            'CREATE ROLE app_runtime WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS',
            v_pwd
        );
    ELSE
        EXECUTE format(
            'ALTER ROLE app_runtime WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS',
            v_pwd
        );
    END IF;
END
$$;

SELECT set_config('maintai.app_runtime_password', '', false);

-- Allow connecting to the current database and using schema public (no DDL).
DO $$
BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO app_runtime', current_database());
END
$$;

GRANT USAGE ON SCHEMA public TO app_runtime;
REVOKE CREATE ON SCHEMA public FROM app_runtime;
