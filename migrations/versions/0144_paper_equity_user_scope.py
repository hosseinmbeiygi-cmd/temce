"""Add owner scope to paper-trading equity history.

Legacy equity rows remain nullable and are intentionally not inferred or
backfilled. New API writes use ``user_id`` and a per-user/date unique index
prevents duplicate daily snapshots during retries.
"""

from __future__ import annotations

from alembic import op

revision = "0144"
down_revision = "0143"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS paper_equity_history "
        "ADD COLUMN IF NOT EXISTS user_id VARCHAR(50) NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_paper_equity_user_id "
        "ON paper_equity_history (user_id)"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_paper_equity_user_date "
        "ON paper_equity_history (user_id, date)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_paper_equity_user_date")
    op.execute("DROP INDEX IF EXISTS ix_paper_equity_user_id")
    op.execute("ALTER TABLE IF EXISTS paper_equity_history DROP COLUMN IF EXISTS user_id")
