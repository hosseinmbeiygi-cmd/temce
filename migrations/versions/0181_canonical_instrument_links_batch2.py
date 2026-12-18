"""Add canonical instrument links to high-value legacy data tables.

This migration is deliberately additive.  Existing rows stay NULL until an
operator-approved, exact provider-identity mapping is available; no symbol,
ISIN, or domain identifier is backfilled by this revision.
"""

from __future__ import annotations

from alembic import op

revision = "0181_canonical_instrument_links_batch2"
down_revision = "0180_fund_instrument_master_scope"
branch_labels = None
depends_on = None

CANONICAL_LINK_TABLES = (
    "symbols",
    "daily_history",
    "intraday_trades",
    "shareholders",
    "transactions",
    "backtest_trades",
    "paper_signal_snapshots",
    "paper_trades",
    "screener_profiles",
    "screener_snapshots",
    "screener_signals",
    "alert_monitors",
    "alert_analyses",
    "alert_notifications",
    "alert_ledger_entries",
    "symbol_alerts",
    "symbol_assessment_snapshots",
    "ml_predictions",
    "stock_live_tape",
    "stock_order_book_l2",
    "stock_indicators_snapshot",
    "stock_quant_signals",
    "stock_news_sentiment",
    "stock_monthly_sales_production",
)


def _constraint_name(table: str) -> str:
    return f"fk_{table}_instrument_id"


def _index_name(table: str) -> str:
    return f"ix_{table}_instrument_id"


def upgrade() -> None:
    for table in CANONICAL_LINK_TABLES:
        op.execute(
            f"""
            DO $$
            BEGIN
                -- Legacy installations may expose the same name through a view.
                -- Only storage tables can own this column, index and foreign key.
                IF EXISTS (
                    SELECT 1 FROM pg_catalog.pg_class
                    WHERE oid = to_regclass('public.{table}') AND relkind IN ('r', 'p')
                ) THEN
                    EXECUTE 'ALTER TABLE public.{table} '
                            'ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50) NULL';
                    EXECUTE 'CREATE INDEX IF NOT EXISTS {_index_name(table)} '
                            'ON public.{table} (instrument_id)';
                    IF to_regclass('public.instrument_master') IS NOT NULL
                       AND NOT EXISTS (
                           SELECT 1 FROM pg_catalog.pg_constraint
                           WHERE conrelid = to_regclass('public.{table}')
                             AND conname = '{_constraint_name(table)}'
                       )
                    THEN
                        EXECUTE 'ALTER TABLE public.{table} ADD CONSTRAINT '
                                '{_constraint_name(table)} FOREIGN KEY '
                                '(instrument_id) REFERENCES public.instrument_master(id)';
                    END IF;
                END IF;
            END $$;
            """
        )


def downgrade() -> None:
    for table in reversed(CANONICAL_LINK_TABLES):
        op.execute(
            f"""
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM pg_catalog.pg_class
                    WHERE oid = to_regclass('public.{table}') AND relkind IN ('r', 'p')
                ) THEN
                    EXECUTE 'ALTER TABLE public.{table} '
                            'DROP CONSTRAINT IF EXISTS {_constraint_name(table)}';
                    EXECUTE 'DROP INDEX IF EXISTS public.{_index_name(table)}';
                    EXECUTE 'ALTER TABLE public.{table} DROP COLUMN IF EXISTS instrument_id';
                END IF;
            END $$;
            """
        )
