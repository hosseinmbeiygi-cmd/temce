"""Add nullable tenant scope to persisted backtest runs.

Existing runs remain tenant-less because their tenant cannot be inferred safely.
New API-created runs are written with the trusted request tenant and are read
only inside that tenant's scope.
"""

from __future__ import annotations

from alembic import op

revision = "0185_backtest_tenant_scope"
down_revision = "0184_portfolio_tenant_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS backtest_runs "
        "ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50) NULL"
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.backtest_runs') IS NOT NULL THEN
                EXECUTE 'CREATE INDEX IF NOT EXISTS ix_backtest_runs_tenant_id '
                        'ON backtest_runs (tenant_id)';
                EXECUTE 'CREATE INDEX IF NOT EXISTS ix_backtest_runs_tenant_created_by '
                        'ON backtest_runs (tenant_id, created_by)';
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_backtest_runs_tenant_created_by")
    op.execute("DROP INDEX IF EXISTS ix_backtest_runs_tenant_id")
    op.execute("ALTER TABLE IF EXISTS backtest_runs DROP COLUMN IF EXISTS tenant_id")
