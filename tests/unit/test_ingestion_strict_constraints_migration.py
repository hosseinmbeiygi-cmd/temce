from pathlib import Path


def test_strict_ingestion_constraints_reject_null_required_fields() -> None:
    migration = Path("migrations/versions/0137_strict_ingestion_required_fields.py")
    assert migration.exists()
    source = migration.read_text(encoding="utf-8")

    assert 'revision = "0137"' in source
    assert 'down_revision = "0136"' in source
    assert "trade_date IS NOT NULL" in source
    assert "price IS NOT NULL" in source
    assert "last_price IS NOT NULL" in source
