"""Contract tests for the additive product-table migration."""

from __future__ import annotations

from pathlib import Path

MIGRATION = Path(__file__).parents[2] / "migrations" / "versions" / "0154_core_product_tables.py"


def test_product_table_migration_covers_currently_missing_runtime_tables() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision = "0154"' in source
    assert 'down_revision = "0153"' in source
    for table in (
        "generation_batches",
        "option_contracts",
        "option_snapshots",
        "option_trades",
        "open_interest_history",
        "volatility_surface",
        "corporate_actions",
        "symbol_alerts",
        "symbol_assessment_snapshots",
        "daily_history",
        "intraday_trades",
    ):
        assert table in source

    for table in (
        "daily_adjust_factors",
        "decision_results",
        "fund_ingestion_runs",
        "fund_market_quotes_cache",
        "fund_portfolio_diffs",
        "fund_symbol_aliases",
    ):
        assert f'"{table}"' in source
    assert 'sa.Column("created_at"' in source
    assert "pg_class" in source
    assert 'if _relation_kind("daily_history") is None:' in source
    assert 'if _relation_kind("intraday_trades") is None:' in source


def test_product_table_migration_downgrade_is_non_destructive() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert "def downgrade()" in source
    assert "No automatic downgrade" in source
    assert "op.drop_table" not in source
    assert "op.drop_column" not in source
