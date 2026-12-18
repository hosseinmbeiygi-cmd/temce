from __future__ import annotations

from pathlib import Path

MIGRATION = (
    Path(__file__).parents[2]
    / "migrations"
    / "versions"
    / "0193_brsapi_instrument_master_fks.py"
)


def test_migration_adds_only_not_valid_canonical_foreign_keys() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision = "0193_brsapi_instrument_master_fks"' in source
    assert 'down_revision = "0192_tabdeal_tenant_scope"' in source
    assert "ADD CONSTRAINT" in source
    assert "NOT VALID" in source
    assert "REFERENCES public.instrument_master(id)" in source
    assert "DROP CONSTRAINT" in source
    assert "DROP COLUMN" not in source
    assert "DROP TABLE" not in source


def test_migration_covers_the_provider_backed_brsapi_tables() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    for table in (
        "brsapi_symbol_snapshots",
        "brsapi_symbol_details",
        "brsapi_candlesticks",
        "brsapi_nav_records",
        "brsapi_option_snapshots",
        "brsapi_intraday_trades",
        "brsapi_historical_daily",
        "brsapi_historical_real_legal",
        "brsapi_ime_futures",
        "brsapi_gold_currency_pro_prices",
        "brsapi_codal_attachments",
    ):
        assert table in source
