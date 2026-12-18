"""Enforce identity and numeric quality for core market tables."""

from __future__ import annotations

from alembic import op

revision = "0138"
down_revision = "0137"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        '''ALTER TABLE "quotes"
           ADD CONSTRAINT ck_quotes_identity
           CHECK (symbol IS NOT NULL AND btrim(symbol) <> '' AND
                  date IS NOT NULL AND btrim(date) <> ''),
           ADD CONSTRAINT ck_quotes_nonnegative
           CHECK (
               (price_close IS NULL OR price_close >= 0) AND
               (price_open IS NULL OR price_open >= 0) AND
               (price_high IS NULL OR price_high >= 0) AND
               (price_low IS NULL OR price_low >= 0) AND
               (price_last IS NULL OR price_last >= 0) AND
               (volume IS NULL OR volume >= 0) AND
               (value IS NULL OR value >= 0) AND
               (trade_count IS NULL OR trade_count >= 0)
           ),
           ADD CONSTRAINT ck_quotes_ohlc_order
           CHECK (price_high IS NULL OR price_low IS NULL OR
                  price_high = 0 OR price_low = 0 OR price_high >= price_low)'''
    )
    op.execute(
        '''ALTER TABLE "trades"
           ADD CONSTRAINT ck_trades_identity
           CHECK (symbol IS NOT NULL AND btrim(symbol) <> '' AND
                  date IS NOT NULL AND btrim(date) <> ''),
           ADD CONSTRAINT ck_trades_nonnegative
           CHECK ((price IS NULL OR price >= 0) AND
                  (volume IS NULL OR volume >= 0) AND
                  (value IS NULL OR value >= 0))'''
    )


def downgrade() -> None:
    op.execute('ALTER TABLE "trades" DROP CONSTRAINT ck_trades_nonnegative')
    op.execute('ALTER TABLE "trades" DROP CONSTRAINT ck_trades_identity')
    op.execute('ALTER TABLE "quotes" DROP CONSTRAINT ck_quotes_ohlc_order')
    op.execute('ALTER TABLE "quotes" DROP CONSTRAINT ck_quotes_nonnegative')
    op.execute('ALTER TABLE "quotes" DROP CONSTRAINT ck_quotes_identity')
