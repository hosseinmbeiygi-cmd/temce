"""Add legacy-safe tenant scope to user-owned portfolios and positions."""

from __future__ import annotations

from alembic import op

revision = "0184_portfolio_tenant_scope"
down_revision = "0183_generated_strategy_tenant_scope"
branch_labels = None
depends_on = None


def _add_column_and_index(table: str) -> None:
    op.execute(
        f"ALTER TABLE IF EXISTS {table} "
        "ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50) NULL"
    )
    op.execute(
        f"""
        DO $$
        BEGIN
            IF to_regclass('public.{table}') IS NOT NULL THEN
                EXECUTE 'CREATE INDEX IF NOT EXISTS ix_{table}_tenant_id '
                        'ON {table} (tenant_id)';
            END IF;
        END $$;
        """
    )


def upgrade() -> None:
    _add_column_and_index("portfolios")
    _add_column_and_index("portfolio_positions")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_portfolio_positions_tenant_id")
    op.execute("DROP INDEX IF EXISTS ix_portfolios_tenant_id")
    op.execute("ALTER TABLE IF EXISTS portfolio_positions DROP COLUMN IF EXISTS tenant_id")
    op.execute("ALTER TABLE IF EXISTS portfolios DROP COLUMN IF EXISTS tenant_id")
