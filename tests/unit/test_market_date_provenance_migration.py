from pathlib import Path


def test_market_date_provenance_migration_adds_dual_calendar_columns() -> None:
    migration = Path("migrations/versions/0140_market_date_provenance.py")
    assert migration.exists()
    source = migration.read_text(encoding="utf-8")

    assert 'revision = "0140"' in source
    assert 'down_revision = "0139"' in source
    assert '"gregorian_date"' in source
    assert '"shamsi_date"' in source
    assert "quotes" in source
    assert "trades" in source
