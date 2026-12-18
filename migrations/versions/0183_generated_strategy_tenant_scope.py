"""Add trusted tenant scope to generated strategies and generation batches.

Existing rows remain tenant-less. Tenant ownership is never inferred from
``user_id`` because legacy users may have belonged to more than one tenant.
"""

from __future__ import annotations

from alembic import op

revision = "0183_generated_strategy_tenant_scope"
down_revision = "0182_canonical_instrument_links_batch3"
branch_labels = None
depends_on = None


def _add_column_and_indexes(table: str) -> None:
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
    _add_column_and_indexes("generated_strategies")
    _add_column_and_indexes("generation_batches")
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.generated_strategies') IS NOT NULL THEN
                EXECUTE 'CREATE INDEX IF NOT EXISTS ix_generated_strategies_tenant_user_status '
                        'ON generated_strategies (tenant_id, user_id, status)';
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_generated_strategies_tenant_user_status")
    op.execute("DROP INDEX IF EXISTS ix_generation_batches_tenant_id")
    op.execute("DROP INDEX IF EXISTS ix_generated_strategies_tenant_id")
    op.execute("ALTER TABLE IF EXISTS generation_batches DROP COLUMN IF EXISTS tenant_id")
    op.execute("ALTER TABLE IF EXISTS generated_strategies DROP COLUMN IF EXISTS tenant_id")
