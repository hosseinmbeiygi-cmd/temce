"""Add owner scope to IME gold futures positions.

Existing positions remain nullable because their owner cannot be inferred
safely. Authenticated API paths only read/write rows for their current user.
"""

from __future__ import annotations

from alembic import op

revision = "0146"
down_revision = "0145"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS gold_futures_positions "
        "ADD COLUMN IF NOT EXISTS user_id VARCHAR(50) NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_gold_futures_positions_user_id "
        "ON gold_futures_positions (user_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_gold_futures_positions_user_id")
    op.execute("ALTER TABLE IF EXISTS gold_futures_positions DROP COLUMN IF EXISTS user_id")
