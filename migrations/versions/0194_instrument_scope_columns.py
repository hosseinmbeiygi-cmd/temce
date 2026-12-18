"""Add nullable canonical instrument scope to remaining data tables.

The schema audit identified these tables as instrument-scoped but missing the
canonical ``instrument_id`` column.  This revision is deliberately additive:
it adds a nullable column and index, then installs a ``NOT VALID`` foreign key
when the table and master registry exist.  It never infers an identity from a
symbol, rewrites existing rows, validates legacy values, or deletes schema.
Reconciliation and ``VALIDATE CONSTRAINT`` remain separate operator-approved
steps.
"""

from __future__ import annotations

import hashlib

from alembic import op

revision = "0194_instrument_scope_columns"
down_revision = "0193_brsapi_instrument_master_fks"
branch_labels = None
depends_on = None


# Derived from the read-only database_schema_audit instrument-scope report.
# Keep this list explicit so a new table cannot silently acquire identity scope
# without review.
INSTRUMENT_SCOPE_TABLES = (
    "alert_analyses",
    "alert_ledger_entries",
    "alert_monitors",
    "alert_notifications",
    "analysis_reports",
    "armor_raw_ingest",
    "backtest_trades",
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
    "funds",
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
    "ml_predictions",
    "ml_symbol_results",
    "orderbook_snapshots",
    "paper_orders",
    "paper_positions",
    "paper_signal_snapshots",
    "paper_trades",
    "pre_buy_reviews",
    "pre_buy_sheets",
    "price_records",
    "queue_analysis_results",
    "screener_daily_scores",
    "screener_profiles",
    "screener_signals",
    "screener_snapshots",
    "signal_accuracy",
    "signal_performance",
    "stock_indicators_snapshot",
    "stock_live_tape",
    "stock_monthly_sales_production",
    "stock_news_sentiment",
    "stock_order_book_l2",
    "stock_quant_signals",
    "symbol_alerts",
    "symbol_assessment_snapshots",
    "symbols",
    "tabdeal_markets",
    "tabdeal_orders",
    "tabdeal_trades",
    "temce_offline_daily_bars",
    "temce_pending_symbol_identity",
    "temce_tsetmc_daily_archive",
    "transactions",
    "watchlist",
)


def _name(prefix: str, table: str) -> str:
    digest = hashlib.sha1(table.encode("ascii"), usedforsecurity=False).hexdigest()[:10]
    return f"{prefix}_{digest}_im"


def upgrade() -> None:
    for table in INSTRUMENT_SCOPE_TABLES:
        index = _name("ix", table)
        constraint = _name("fk", table)
        op.execute(
            f"""
            DO $$
            BEGIN
                IF to_regclass('public.{table}') IS NOT NULL
                   AND to_regclass('public.instrument_master') IS NOT NULL
                THEN
                    EXECUTE 'ALTER TABLE public.{table} '
                            'ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)';
                    EXECUTE 'CREATE INDEX IF NOT EXISTS {index} '
                            'ON public.{table} (instrument_id)';
                    IF NOT EXISTS (
                        SELECT 1
                        FROM pg_constraint
                        WHERE conname = '{constraint}'
                    )
                    THEN
                        EXECUTE 'ALTER TABLE public.{table} '
                                'ADD CONSTRAINT {constraint} '
                                'FOREIGN KEY (instrument_id) '
                                'REFERENCES public.instrument_master(id) NOT VALID';
                    END IF;
                END IF;
            END $$;
            """
        )


def downgrade() -> None:
    # Columns and identity evidence are retained.  Only deferred constraints
    # may be removed by an explicitly reviewed rollback.
    for table in reversed(INSTRUMENT_SCOPE_TABLES):
        op.execute(
            f"ALTER TABLE IF EXISTS public.{table} "
            f"DROP CONSTRAINT IF EXISTS {_name('fk', table)}"
        )
