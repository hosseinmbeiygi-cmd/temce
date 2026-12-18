"""Enforce the canonical data contract at the PostgreSQL boundary.

The application validates events before writing them, but these tables are also
reachable from replay/maintenance code.  Database checks keep a bypass from
silently reintroducing impossible market data.
"""

from __future__ import annotations

from alembic import op

revision = "0136"
down_revision = "0135"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        '''ALTER TABLE "trade_ticks"
           ADD CONSTRAINT ck_trade_ticks_trade_date
           CHECK (trade_date BETWEEN 19000101 AND 21001231),
           ADD CONSTRAINT ck_trade_ticks_price
           CHECK (price IS NULL OR price >= 0),
           ADD CONSTRAINT ck_trade_ticks_volume
           CHECK (volume >= 0),
           ADD CONSTRAINT ck_trade_ticks_value
           CHECK (value IS NULL OR value >= 0),
           ADD CONSTRAINT ck_trade_ticks_trade_count
           CHECK (trade_count >= 0)'''
    )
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
           ),
           ADD CONSTRAINT ck_ingestion_snapshots_counts
           CHECK (volume >= 0 AND trade_count >= 0 AND base_volume >= 0 AND (value IS NULL OR value >= 0))'''
    )
    op.execute(
        '''ALTER TABLE "orderbook_events"
           ADD CONSTRAINT ck_orderbook_events_side
           CHECK (side IN ('bid', 'ask')),
           ADD CONSTRAINT ck_orderbook_events_price
           CHECK (price > 0),
           ADD CONSTRAINT ck_orderbook_events_counts
           CHECK (volume >= 0 AND order_count >= 0 AND rank >= 0)'''
    )
    op.execute(
        '''ALTER TABLE "daily_ohlcv"
           ADD CONSTRAINT ck_daily_ohlcv_trade_date
           CHECK (trade_date BETWEEN 19000101 AND 21001231),
           ADD CONSTRAINT ck_daily_ohlcv_close
           CHECK (close IS NOT NULL),
           ADD CONSTRAINT ck_daily_ohlcv_prices
           CHECK (
               (open IS NULL OR open >= 0) AND
               (high IS NULL OR high >= 0) AND
               (low IS NULL OR low >= 0) AND
               (close >= 0) AND
               (high IS NULL OR open IS NULL OR open = 0 OR high = 0 OR high >= open) AND
               (high IS NULL OR close = 0 OR high = 0 OR high >= close) AND
               (low IS NULL OR open IS NULL OR open = 0 OR low = 0 OR low <= open) AND
               (low IS NULL OR close = 0 OR low = 0 OR low <= close) AND
               (high IS NULL OR low IS NULL OR high = 0 OR low = 0 OR high >= low)
           ),
           ADD CONSTRAINT ck_daily_ohlcv_counts
           CHECK (volume >= 0 AND trade_count >= 0 AND (value IS NULL OR value >= 0))'''
    )


def downgrade() -> None:
    for table, names in (
        ("daily_ohlcv", ("ck_daily_ohlcv_counts", "ck_daily_ohlcv_prices", "ck_daily_ohlcv_close", "ck_daily_ohlcv_trade_date")),
        ("orderbook_events", ("ck_orderbook_events_counts", "ck_orderbook_events_price", "ck_orderbook_events_side")),
        ("ingestion_market_snapshots", ("ck_ingestion_snapshots_counts", "ck_ingestion_snapshots_prices")),
        ("trade_ticks", ("ck_trade_ticks_trade_count", "ck_trade_ticks_value", "ck_trade_ticks_volume", "ck_trade_ticks_price", "ck_trade_ticks_trade_date")),
    ):
        for name in names:
            op.drop_constraint(name, table_name=table, type_="check")
