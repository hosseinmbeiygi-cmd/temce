from pathlib import Path


def test_quote_trade_quality_migration_enforces_identity_and_numeric_values() -> None:
    migration = Path("migrations/versions/0138_quote_trade_quality_constraints.py")
    source = migration.read_text(encoding="utf-8")

    assert 'revision = "0138"' in source
    assert 'down_revision = "0137"' in source
    assert "ck_quotes_identity" in source
    assert "ck_quotes_nonnegative" in source
    assert "ck_quotes_ohlc_order" in source
    assert "ck_trades_identity" in source
    assert "ck_trades_nonnegative" in source
    assert "btrim(symbol) <> ''" in source
    assert "btrim(date) <> ''" in source
