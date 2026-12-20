"""Add SECURITY DEFINER fn_recover_stale_analyses for Render restart recovery (ADR-007).

Revision ID: 0002_stale_job_recovery_fn
Revises: 0001_initial_schema
Create Date: 2026-12-19
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002_stale_job_recovery_fn"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION fn_recover_stale_analyses(p_stale_minutes integer DEFAULT 5)
        RETURNS integer
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
        DECLARE
            v_updated integer := 0;
            v_cutoff timestamptz := now() - make_interval(mins => GREATEST(1, p_stale_minutes));
        BEGIN
            UPDATE ai_analyses
            SET status = 'failed',
                stage = 'failed',
                error_code = 'AI_UNAVAILABLE',
                error_message = 'Analysis interrupted by server restart. Please retry.',
                completed_at = now(),
                updated_at = now()
            WHERE status = 'processing'
              AND coalesce(started_at, updated_at, created_at) < v_cutoff;

            GET DIAGNOSTICS v_updated = ROW_COUNT;
            RETURN v_updated;
        END;
        $$;
        """
    )

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
                REVOKE ALL ON FUNCTION fn_recover_stale_analyses(integer) FROM PUBLIC;
                GRANT EXECUTE ON FUNCTION fn_recover_stale_analyses(integer) TO app_runtime;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS fn_recover_stale_analyses(integer)")
