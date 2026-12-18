"""Add nullable tenant scope to personal analysis resources.

Legacy rows remain tenant-less because their tenant cannot be inferred safely.
New application writes populate the trusted request tenant; compatibility reads
may still match a tenant-less row only when its user owner matches.
"""

from __future__ import annotations

from alembic import op

revision = "0186_personal_resource_tenant_scope"
down_revision = "0185_backtest_tenant_scope"
branch_labels = None
depends_on = None

TABLES = (
    "symbol_alerts",
    "symbol_assessment_snapshots",
    "saved_filters",
    "pre_buy_sheets",
    "pre_buy_reviews",
)


def upgrade() -> None:
    for table in TABLES:
        op.execute(
            f"ALTER TABLE IF EXISTS {table} "
            "ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50) NULL"
        )
        op.execute(
            f"CREATE INDEX IF NOT EXISTS ix_{table}_tenant_id "
            f"ON {table} (tenant_id)"
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP INDEX IF EXISTS ix_{table}_tenant_id")
        op.execute(f"ALTER TABLE IF EXISTS {table} DROP COLUMN IF EXISTS tenant_id")

