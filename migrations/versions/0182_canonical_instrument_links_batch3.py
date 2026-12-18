"""Add canonical instrument links to the remaining reviewed data tables.

This migration is deliberately additive. Existing rows stay NULL until an
operator-approved, exact provider-identity mapping is available; no symbol,
ISIN, or domain identifier is inferred by this revision.
"""

from __future__ import annotations

from alembic import op

revision = "0182_canonical_instrument_links_batch3"
down_revision = "0181_canonical_instrument_links_batch2"
branch_labels = None
depends_on = None

CANONICAL_LINK_TABLES = (
    "analysis_reports",
    "armor_raw_ingest",
    "codal_announcements_deprecated",
    "codal_audit_summary",
    "codal_financial_statements",
    "compare_results",
    "data_gaps",
    "data_quality_log",
    "decision_results",
    "diagnostic_findings",
    "dim_company",
    "forecast_records",
    "fund_capabilities",
    "fund_holdings",
    "fund_ingestion_quarantine",
    "fund_market_quotes_cache",
    "fund_nav_history",
    "fund_portfolio_reports",
    "fund_symbol_aliases",
    "generated_strategies",
    "gold_alert_events",
    "gold_alert_rules",
    "gold_holdings",
    "gold_option_iv_history",
    "gold_trades",
    "instruments",
    "market_snapshots",
    "market_ticks",
    "ml_engineered_features",
    "ml_symbol_results",
    "orderbook_snapshots",
    "paper_orders",
    "paper_positions",
    "pre_buy_reviews",
    "pre_buy_sheets",
    "price_records",
    "queue_analysis_results",
    "screener_daily_scores",
    "signal_accuracy",
    "signal_performance",
    "tabdeal_markets",
    "tabdeal_orders",
    "tabdeal_trades",
    "watchlist",
)


def _constraint_name(table: str) -> str:
    return f"fk_{table}_instrument_id_batch3"


def _index_name(table: str) -> str:
    return f"ix_{table}_instrument_id_batch3"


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
