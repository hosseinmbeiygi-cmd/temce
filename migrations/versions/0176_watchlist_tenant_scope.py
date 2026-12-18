"""Add trusted tenant scope to the user-owned watchlist.

Legacy rows remain tenant-less. They are not guessed or backfilled; callers
with a trusted tenant context can only see rows written for that tenant.
"""

from __future__ import annotations

from alembic import op

revision = "0176_watchlist_tenant_scope"
down_revision = "0175_alert_equity_tenant_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE watchlist ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50)")
    op.execute("DROP INDEX IF EXISTS uq_watchlist_user_symbol")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_watchlist_tenant_user_symbol "
        "ON watchlist (tenant_id, user_id, symbol) WHERE tenant_id IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_watchlist_legacy_user_symbol "
        "ON watchlist (user_id, symbol) WHERE tenant_id IS NULL"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_watchlist_tenant_id ON watchlist (tenant_id)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_watchlist_tenant_user_id "
        "ON watchlist (tenant_id, user_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_watchlist_tenant_user_id")
    op.execute("DROP INDEX IF EXISTS ix_watchlist_tenant_id")
    op.execute("DROP INDEX IF EXISTS uq_watchlist_tenant_user_symbol")
    op.execute("DROP INDEX IF EXISTS uq_watchlist_legacy_user_symbol")
    op.execute("ALTER TABLE watchlist DROP COLUMN IF EXISTS tenant_id")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_watchlist_user_symbol "
        "ON watchlist (user_id, symbol)"
    )
