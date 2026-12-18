"""Add nullable tenant scope to gold futures positions."""

from __future__ import annotations

from alembic import op

revision = "0188_gold_position_tenant_scope"
down_revision = "0187_compare_result_tenant_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS gold_futures_positions "
        "ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50) NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_gold_futures_positions_tenant_id "
        "ON gold_futures_positions (tenant_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_gold_futures_positions_tenant_id")
    op.execute(
        "ALTER TABLE IF EXISTS gold_futures_positions "
        "DROP COLUMN IF EXISTS tenant_id"
    )
