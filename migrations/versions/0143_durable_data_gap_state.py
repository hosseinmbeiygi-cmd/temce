"""Persist data-gap lifecycle state without inferring legacy history.

The existing ``data_gaps`` rows only record that a source failed.  These
additive columns make the lifecycle explicit so consumers can keep signals
suspended until catch-up has actually completed.  Legacy rows intentionally
remain ``unknown``; their timestamps are not reinterpreted.
"""

from __future__ import annotations

from alembic import op

revision = "0143"
down_revision = "0142"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS data_gaps "
        "ADD COLUMN IF NOT EXISTS status VARCHAR(20) NOT NULL DEFAULT 'unknown'"
    )
    op.execute(
        "ALTER TABLE IF EXISTS data_gaps "
        "ADD COLUMN IF NOT EXISTS source VARCHAR(64) NULL"
    )
    op.execute(
        "ALTER TABLE IF EXISTS data_gaps "
        "ADD COLUMN IF NOT EXISTS last_valid_at TIMESTAMP WITHOUT TIME ZONE NULL"
    )
    op.execute(
        "ALTER TABLE IF EXISTS data_gaps "
        "ADD COLUMN IF NOT EXISTS detected_at TIMESTAMP WITHOUT TIME ZONE NULL"
    )
    op.execute(
        "ALTER TABLE IF EXISTS data_gaps "
        "ADD COLUMN IF NOT EXISTS resumed_at TIMESTAMP WITHOUT TIME ZONE NULL"
    )
    op.execute(
        "ALTER TABLE IF EXISTS data_gaps "
        "ADD COLUMN IF NOT EXISTS healed_through TIMESTAMP WITHOUT TIME ZONE NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_data_gaps_symbol_status "
        "ON data_gaps (symbol, status)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_data_gaps_symbol_status")
    for column in ("healed_through", "resumed_at", "detected_at", "last_valid_at", "source", "status"):
        op.execute(f"ALTER TABLE IF EXISTS data_gaps DROP COLUMN IF EXISTS {column}")
