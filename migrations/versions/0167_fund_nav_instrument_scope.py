"""Add an optional canonical instrument scope to fund NAV history.

The existing fund_id is a fund-domain identity and is not necessarily the
provider instrument id.  No symbol-based backfill is safe, so this migration
only adds a nullable, auditable link for exact matches supplied by callers.
"""

from __future__ import annotations

from alembic import op

revision = "0167"
down_revision = "0166"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS fund_nav_history "
        "ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50) NULL"
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.fund_nav_history') IS NOT NULL
               AND to_regclass('public.instrument_master') IS NOT NULL
               AND NOT EXISTS (
                   SELECT 1 FROM pg_constraint
                   WHERE conname = 'fk_fund_nav_history_instrument_id'
               )
            THEN
                ALTER TABLE fund_nav_history
                    ADD CONSTRAINT fk_fund_nav_history_instrument_id
                    FOREIGN KEY (instrument_id) REFERENCES instrument_master(id);
            END IF;
        END $$;
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_fund_nav_history_instrument_id "
        "ON fund_nav_history (instrument_id)"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS fund_nav_history "
        "DROP CONSTRAINT IF EXISTS fk_fund_nav_history_instrument_id"
    )
    op.execute("DROP INDEX IF EXISTS ix_fund_nav_history_instrument_id")
    op.execute(
        "ALTER TABLE IF EXISTS fund_nav_history DROP COLUMN IF EXISTS instrument_id"
    )
