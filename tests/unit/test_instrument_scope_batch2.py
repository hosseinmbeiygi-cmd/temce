"""Contract tests for the next additive instrument-master link batch.

These tests intentionally verify the repository schema only.  They do not
connect to or alter the current database, and they do not infer legacy
identities from a ticker/symbol.
"""

from __future__ import annotations

from pathlib import Path

EXPECTED_TABLES = {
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
}


def test_batch2_models_expose_nullable_canonical_instrument_id() -> None:
    from models.base import Base

    missing = {
        table.name
        for table in Base.metadata.tables.values()
        if table.name in EXPECTED_TABLES and "instrument_id" not in table.c
    }
    assert not missing, f"missing instrument_id on batch-2 models: {sorted(missing)}"

    for table_name in EXPECTED_TABLES:
        column = Base.metadata.tables[table_name].c.instrument_id
        assert column.nullable is True
        assert column.type.length == 50


def test_batch2_migration_is_additive_and_never_backfills() -> None:
    migration = Path(__file__).parents[2] / "migrations" / "versions" / "0181_canonical_instrument_links_batch2.py"
    source = migration.read_text(encoding="utf-8")
    assert 'revision = "0181_canonical_instrument_links_batch2"' in source
    assert 'down_revision = "0180_fund_instrument_master_scope"' in source
    assert "ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50) NULL" in source
    assert "CREATE INDEX IF NOT EXISTS" in source
    assert "UPDATE " not in source.upper()
    assert "INSERT INTO" not in source.upper()
    assert "DROP TABLE" not in source.upper()


def test_batch2_migration_has_reversible_drop_for_each_link() -> None:
    migration = Path(__file__).parents[2] / "migrations" / "versions" / "0181_canonical_instrument_links_batch2.py"
    source = migration.read_text(encoding="utf-8")
    assert "CANONICAL_LINK_TABLES = (" in source
    for table in EXPECTED_TABLES:
        assert f'"{table}"' in source
    assert "DROP COLUMN IF EXISTS instrument_id" in source
