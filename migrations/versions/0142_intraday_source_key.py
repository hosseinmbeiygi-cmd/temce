"""Add replay-safe identity for newly imported BrsApi intraday trades.

Legacy rows are left untouched and may keep ``NULL``. PostgreSQL unique
indexes allow multiple NULL values, so the additive key protects new imports
without guessing or deleting historical duplicates.
"""

from __future__ import annotations

from alembic import op

revision = "0142"
down_revision = "0141"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS brsapi_intraday_trades "
        "ADD COLUMN IF NOT EXISTS source_key VARCHAR(64) NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_brsapi_intraday_source_key "
        "ON brsapi_intraday_trades (source_key)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_brsapi_intraday_source_key")
    op.execute(
        "ALTER TABLE IF EXISTS brsapi_intraday_trades "
        "DROP COLUMN IF EXISTS source_key"
    )
