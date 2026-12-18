"""Add nullable tenant scope to saved backtest comparison results."""

from __future__ import annotations

from alembic import op

revision = "0187_compare_result_tenant_scope"
down_revision = "0186_personal_resource_tenant_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS compare_results "
        "ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50) NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_compare_results_tenant_id "
        "ON compare_results (tenant_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_compare_results_tenant_id")
    op.execute("ALTER TABLE IF EXISTS compare_results DROP COLUMN IF EXISTS tenant_id")

