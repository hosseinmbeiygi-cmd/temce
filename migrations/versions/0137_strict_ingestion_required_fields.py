"""Reject missing identity fields that PostgreSQL CHECK treats as unknown."""

from __future__ import annotations

from alembic import op

revision = "0137"
down_revision = "0136"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute('ALTER TABLE "trade_ticks" DROP CONSTRAINT ck_trade_ticks_trade_date')
    op.execute(
        '''ALTER TABLE "trade_ticks"
           ADD CONSTRAINT ck_trade_ticks_trade_date
           CHECK (trade_date IS NOT NULL AND trade_date BETWEEN 19000101 AND 21001231)'''
    )
    op.execute('ALTER TABLE "trade_ticks" DROP CONSTRAINT ck_trade_ticks_price')
    op.execute(
        '''ALTER TABLE "trade_ticks"
           ADD CONSTRAINT ck_trade_ticks_price
           CHECK (price IS NOT NULL AND price >= 0)'''
    )

    op.execute('ALTER TABLE "daily_ohlcv" DROP CONSTRAINT ck_daily_ohlcv_trade_date')
    op.execute(
        '''ALTER TABLE "daily_ohlcv"
           ADD CONSTRAINT ck_daily_ohlcv_trade_date
           CHECK (trade_date IS NOT NULL AND trade_date BETWEEN 19000101 AND 21001231)'''
    )

    op.execute('ALTER TABLE "ingestion_market_snapshots" DROP CONSTRAINT ck_ingestion_snapshots_prices')
    op.execute(
        '''ALTER TABLE "ingestion_market_snapshots"
           ADD CONSTRAINT ck_ingestion_snapshots_prices
           CHECK (
               (last_price IS NOT NULL OR close_price IS NOT NULL OR first_price IS NOT NULL OR high_price IS NOT NULL OR low_price IS NOT NULL) AND
               (last_price IS NULL OR last_price >= 0) AND
               (close_price IS NULL OR close_price >= 0) AND
               (first_price IS NULL OR first_price >= 0) AND
               (high_price IS NULL OR high_price >= 0) AND
               (low_price IS NULL OR low_price >= 0) AND
               (high_price IS NULL OR low_price IS NULL OR high_price = 0 OR low_price = 0 OR high_price >= low_price)
           )'''
    )


def downgrade() -> None:
    op.execute('ALTER TABLE "ingestion_market_snapshots" DROP CONSTRAINT ck_ingestion_snapshots_prices')
    op.execute(
        '''ALTER TABLE "ingestion_market_snapshots"
           ADD CONSTRAINT ck_ingestion_snapshots_prices
           CHECK (
               (last_price IS NULL OR last_price >= 0) AND
               (close_price IS NULL OR close_price >= 0) AND
               (first_price IS NULL OR first_price >= 0) AND
               (high_price IS NULL OR high_price >= 0) AND
               (low_price IS NULL OR low_price >= 0) AND
               (high_price IS NULL OR low_price IS NULL OR high_price = 0 OR low_price = 0 OR high_price >= low_price)
           )'''
    )
    op.execute('ALTER TABLE "daily_ohlcv" DROP CONSTRAINT ck_daily_ohlcv_trade_date')
    op.execute(
        '''ALTER TABLE "daily_ohlcv"
           ADD CONSTRAINT ck_daily_ohlcv_trade_date
           CHECK (trade_date BETWEEN 19000101 AND 21001231)'''
    )
    op.execute('ALTER TABLE "trade_ticks" DROP CONSTRAINT ck_trade_ticks_price')
    op.execute(
        '''ALTER TABLE "trade_ticks"
           ADD CONSTRAINT ck_trade_ticks_price
           CHECK (price IS NULL OR price >= 0)'''
    )
    op.execute('ALTER TABLE "trade_ticks" DROP CONSTRAINT ck_trade_ticks_trade_date')
    op.execute(
        '''ALTER TABLE "trade_ticks"
           ADD CONSTRAINT ck_trade_ticks_trade_date
           CHECK (trade_date BETWEEN 19000101 AND 21001231)'''
    )
