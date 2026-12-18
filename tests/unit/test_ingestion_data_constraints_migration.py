from pathlib import Path


def test_ingestion_constraints_migration_guards_all_storage_tables() -> None:
    migration = Path("migrations/versions/0136_ingestion_data_quality_constraints.py")
    assert migration.exists()
    source = migration.read_text(encoding="utf-8")

    assert 'revision = "0136"' in source
    assert 'down_revision = "0135"' in source
    for table in ("trade_ticks", "ingestion_market_snapshots", "orderbook_events", "daily_ohlcv"):
        assert f'ALTER TABLE "{table}"' in source
    for check_name in (
        "trade_date",
        "price",
        "volume",
        "trade_count",
        "side",
        "ohlc",
    ):
        assert check_name in source
