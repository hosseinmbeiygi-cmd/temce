"""Add nullable canonical instrument scope to option-domain tables.

The fields are intentionally nullable and are not backfilled by symbol text.
Option contracts from different providers/markets can share display names,
so reconciliation must use a provider-backed identity in a separate step.
"""

from __future__ import annotations

from alembic import op

revision = "0162"
down_revision = "0161"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE option_contracts ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_option_contracts_instrument_id ON option_contracts (instrument_id)"
    )
    op.execute(
        "ALTER TABLE option_snapshots ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_option_snapshots_instrument_id ON option_snapshots (instrument_id)"
    )
    op.execute(
        "ALTER TABLE option_trades ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_option_trades_instrument_id ON option_trades (instrument_id)"
    )
    op.execute(
        "ALTER TABLE open_interest_history ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_open_interest_history_instrument_id ON open_interest_history (instrument_id)"
    )
    op.execute(
        "ALTER TABLE volatility_surface ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_volatility_surface_instrument_id ON volatility_surface (instrument_id)"
    )
    op.execute(
        "ALTER TABLE corporate_actions ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_corporate_actions_instrument_id ON corporate_actions (instrument_id)"
    )
    op.execute(
        "ALTER TABLE options ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_options_instrument_id ON options (instrument_id)"
    )


def downgrade() -> None:
    raise RuntimeError(
        "No automatic downgrade: option identity columns are additive and "
        "must be retained until an explicitly reviewed archival plan exists."
    )

