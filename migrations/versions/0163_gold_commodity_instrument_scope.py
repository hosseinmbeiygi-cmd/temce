"""Add nullable canonical instrument scope to gold and commodity data."""

from __future__ import annotations

from alembic import op

revision = "0163"
down_revision = "0162"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE gold_currency_prices ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_gold_currency_prices_instrument_id ON gold_currency_prices (instrument_id)"
    )
    op.execute(
        "ALTER TABLE commodity_trades ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_commodity_trades_instrument_id ON commodity_trades (instrument_id)"
    )
    op.execute(
        "ALTER TABLE commodity_futures ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_commodity_futures_instrument_id ON commodity_futures (instrument_id)"
    )
    op.execute(
        "ALTER TABLE commodity_certificates ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_commodity_certificates_instrument_id ON commodity_certificates (instrument_id)"
    )
    op.execute(
        "ALTER TABLE commodity_prices ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_commodity_prices_instrument_id ON commodity_prices (instrument_id)"
    )
    op.execute(
        "ALTER TABLE commodity_funds ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_commodity_funds_instrument_id ON commodity_funds (instrument_id)"
    )
    op.execute(
        "ALTER TABLE commodity_options ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_commodity_options_instrument_id ON commodity_options (instrument_id)"
    )
    op.execute(
        "ALTER TABLE gold_snapshots ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_gold_snapshots_instrument_id ON gold_snapshots (instrument_id)"
    )
    op.execute(
        "ALTER TABLE gold_fund_nav ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_gold_fund_nav_instrument_id ON gold_fund_nav (instrument_id)"
    )


def downgrade() -> None:
    raise RuntimeError(
        "No automatic downgrade: gold/commodity identity columns are additive "
        "and must be retained until an explicitly reviewed archival plan exists."
    )

