"""Contract for the remaining active instrument-data link migration batch."""

from __future__ import annotations

from pathlib import Path

EXPECTED_TABLES = {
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
}


def _migration_source() -> str:
    return (
        Path(__file__).parents[2]
        / "migrations"
        / "versions"
        / "0182_canonical_instrument_links_batch3.py"
    ).read_text(encoding="utf-8")


def test_batch3_migration_covers_remaining_reviewed_tables() -> None:
    source = _migration_source()
    assert 'revision = "0182_canonical_instrument_links_batch3"' in source
    assert 'down_revision = "0181_canonical_instrument_links_batch2"' in source
    assert "ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50) NULL" in source
    for table in EXPECTED_TABLES:
        assert f'"{table}"' in source


def test_batch3_is_additive_and_reversible_without_backfill() -> None:
    source = _migration_source()
    assert "CREATE INDEX IF NOT EXISTS" in source
    assert "REFERENCES public.instrument_master(id)" in source
    assert "DROP COLUMN IF EXISTS instrument_id" in source
    assert "UPDATE " not in source.upper()
    assert "INSERT INTO" not in source.upper()
    assert "DROP TABLE" not in source.upper()


def test_batch3_mapped_models_expose_nullable_canonical_instrument_id() -> None:
    from models.base import Base

    mapped_tables = {
        mapper.local_table.name: mapper.local_table
        for mapper in Base.registry.mappers
        if mapper.local_table.name in EXPECTED_TABLES
    }
    missing = sorted(
        table_name
        for table_name, table in mapped_tables.items()
        if "instrument_id" not in table.c
    )
    assert not missing, f"missing instrument_id on batch-3 ORM models: {missing}"

    for table in mapped_tables.values():
        column = table.c.instrument_id
        assert column.nullable is True
        assert column.type.length == 50


def test_pending_chain_keeps_fund_master_link_in_0180() -> None:
    source = (
        Path(__file__).parents[2]
        / "migrations"
        / "versions"
        / "0180_fund_instrument_master_scope.py"
    ).read_text(encoding="utf-8")
    assert 'revision = "0180_fund_instrument_master_scope"' in source
    assert 'ALTER TABLE IF EXISTS funds' in source
    assert "REFERENCES instrument_master(id)" in source
    assert "DROP TABLE" not in source.upper()
