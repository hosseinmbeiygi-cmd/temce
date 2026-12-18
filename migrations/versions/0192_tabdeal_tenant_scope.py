"""Add nullable tenant scope to private Tabdeal persistence tables."""

from __future__ import annotations

from alembic import op

revision = "0192_tabdeal_tenant_scope"
down_revision = "0191_ml_prediction_tenant_scope"
branch_labels = None
depends_on = None


_TABLES = (
    "tabdeal_orders",
    "tabdeal_trades",
    "tabdeal_accounts",
    "tabdeal_balances",
    "tabdeal_listen_keys",
)


def upgrade() -> None:
    for table in _TABLES:
        op.execute(
            f"""
            DO $$
            BEGIN
                IF to_regclass('public.{table}') IS NOT NULL THEN
                    EXECUTE 'ALTER TABLE public.{table} '
                            'ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50) NULL';
                    EXECUTE 'CREATE INDEX IF NOT EXISTS ix_{table}_tenant_id '
                            'ON public.{table} (tenant_id)';
                END IF;
            END $$;
            """
        )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.execute(f"DROP INDEX IF EXISTS ix_{table}_tenant_id")
        op.execute(
            f"ALTER TABLE IF EXISTS {table} DROP COLUMN IF EXISTS tenant_id"
        )
