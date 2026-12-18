"""Add owner scope to private Tabdeal persistence tables."""

from __future__ import annotations

from alembic import op

revision = "0169"
down_revision = "0168"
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
                            'ADD COLUMN IF NOT EXISTS owner_id VARCHAR(50) NULL';
                    EXECUTE 'CREATE INDEX IF NOT EXISTS ix_{table}_owner_id '
                            'ON public.{table} (owner_id)';
                END IF;
            END $$;
            """
        )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.execute(f"DROP INDEX IF EXISTS ix_{table}_owner_id")
        op.execute(f"ALTER TABLE IF EXISTS {table} DROP COLUMN IF EXISTS owner_id")
