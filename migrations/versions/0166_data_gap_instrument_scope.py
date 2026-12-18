"""Add an optional canonical instrument scope to durable data gaps.

Existing gaps are intentionally not backfilled: a symbol-only legacy row does
not prove identity.  New ingestion callers may supply an exact
``instrument_master.id`` when the provider has already resolved it.
"""

from __future__ import annotations

from alembic import op

revision = "0166"
down_revision = "0165"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS data_gaps "
        "ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50) NULL"
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.data_gaps') IS NOT NULL
               AND to_regclass('public.instrument_master') IS NOT NULL
               AND NOT EXISTS (
                   SELECT 1 FROM pg_constraint
                   WHERE conname = 'fk_data_gaps_instrument_id'
               )
            THEN
                ALTER TABLE data_gaps
                    ADD CONSTRAINT fk_data_gaps_instrument_id
                    FOREIGN KEY (instrument_id) REFERENCES instrument_master(id);
            END IF;
        END $$;
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_data_gaps_instrument_id "
        "ON data_gaps (instrument_id)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE IF EXISTS data_gaps DROP CONSTRAINT IF EXISTS fk_data_gaps_instrument_id")
    op.execute("DROP INDEX IF EXISTS ix_data_gaps_instrument_id")
    op.execute("ALTER TABLE IF EXISTS data_gaps DROP COLUMN IF EXISTS instrument_id")
