from __future__ import annotations

from pathlib import Path

MIGRATION = (
    Path(__file__).parents[2]
    / "migrations"
    / "versions"
    / "0194_instrument_scope_columns.py"
)


def test_migration_is_additive_and_uses_deferred_canonical_foreign_keys() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision = "0194_instrument_scope_columns"' in source
    assert 'down_revision = "0193_brsapi_instrument_master_fks"' in source
    assert "ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)" in source
    assert "CREATE INDEX IF NOT EXISTS" in source
    assert "NOT VALID" in source
    assert "REFERENCES public.instrument_master(id)" in source
    assert "DROP COLUMN" not in source
    assert "DROP TABLE" not in source


def test_migration_covers_every_reviewed_missing_instrument_scope_table() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    for table in (
        "alert_analyses",
        "backtest_trades",
        "data_gaps",
        "fund_nav_history",
        "funds",
        "instruments",
        "ml_predictions",
        "paper_trades",
        "screener_snapshots",
        "signal_accuracy",
        "stock_live_tape",
        "symbols",
        "transactions",
        "watchlist",
    ):
        assert table in source
