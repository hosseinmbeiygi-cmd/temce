from __future__ import annotations

from pathlib import Path

MIGRATION = Path(__file__).parents[2] / "migrations" / "versions" / "0162_options_instrument_scope.py"


def test_options_scope_migration_is_additive_for_all_option_tables() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert "DROP TABLE" not in source.upper()
    for table in (
        "option_contracts",
        "option_snapshots",
        "option_trades",
        "open_interest_history",
        "volatility_surface",
        "corporate_actions",
        "options",
    ):
        assert f"{table}" in source
    assert source.count("ADD COLUMN IF NOT EXISTS instrument_id") == 7


def test_options_scope_migration_does_not_guess_backfill() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert "UPDATE " not in source.upper()
    assert "No automatic downgrade" in source

