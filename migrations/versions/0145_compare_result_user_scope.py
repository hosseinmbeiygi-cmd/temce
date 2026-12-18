"""Add owner scope to saved backtest comparison results.

Existing rows are left nullable because their author cannot be inferred safely.
They are excluded from authenticated user history reads until an explicit
operator migration policy exists.
"""

from __future__ import annotations

from alembic import op

revision = "0145"
down_revision = "0144"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS compare_results "
        "ADD COLUMN IF NOT EXISTS user_id VARCHAR(50) NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_compare_results_user_id "
        "ON compare_results (user_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_compare_results_user_id")
    op.execute("ALTER TABLE IF EXISTS compare_results DROP COLUMN IF EXISTS user_id")
