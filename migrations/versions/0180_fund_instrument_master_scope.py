"""Add the canonical instrument link to fund rows.

``funds.id`` is a fund-domain identifier and ``funds.symbol`` is a provider
label; neither is proof of identity in ``instrument_master``.  The column is
therefore nullable and no legacy row is backfilled by this migration.
"""

from __future__ import annotations

from alembic import op

revision = "0180_fund_instrument_master_scope"
down_revision = "0179_quote_execution_source_time"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS funds "
        "ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50) NULL"
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.funds') IS NOT NULL
               AND to_regclass('public.instrument_master') IS NOT NULL
               AND NOT EXISTS (
                   SELECT 1 FROM pg_constraint
                   WHERE conname = 'fk_funds_instrument_id'
               )
            THEN
                ALTER TABLE funds
                    ADD CONSTRAINT fk_funds_instrument_id
                    FOREIGN KEY (instrument_id) REFERENCES instrument_master(id);
            END IF;
        END $$;
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_funds_instrument_id "
        "ON funds (instrument_id)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE IF EXISTS funds DROP CONSTRAINT IF EXISTS fk_funds_instrument_id")
    op.execute("DROP INDEX IF EXISTS ix_funds_instrument_id")
    op.execute("ALTER TABLE IF EXISTS funds DROP COLUMN IF EXISTS instrument_id")

