from __future__ import annotations

from pathlib import Path

MIGRATION = Path(__file__).parents[2] / "migrations" / "versions" / "0163_gold_commodity_instrument_scope.py"


def test_gold_commodity_scope_migration_is_additive() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert "DROP TABLE" not in source.upper()
    for table in (
        "gold_currency_prices",
        "commodity_trades",
        "commodity_futures",
        "commodity_certificates",
        "commodity_prices",
        "commodity_funds",
        "commodity_options",
        "gold_snapshots",
        "gold_fund_nav",
    ):
        assert table in source
    assert source.count("ADD COLUMN IF NOT EXISTS instrument_id") == 9


def test_gold_commodity_scope_does_not_guess_identity() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert "UPDATE " not in source.upper()
    assert "No automatic downgrade" in source

