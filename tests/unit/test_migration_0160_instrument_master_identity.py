from __future__ import annotations

from pathlib import Path

MIGRATION = Path(__file__).parents[2] / "migrations" / "versions" / "0160_instrument_master_l18_identity.py"


def test_instrument_master_identity_migration_is_non_destructive() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert "DROP TABLE" not in source.upper()
    assert "DROP CONSTRAINT IF EXISTS uq_instrument_master_l18_market" in source
    assert "CREATE INDEX IF NOT EXISTS ix_instrument_master_l18_market" in source


def test_instrument_master_identity_downgrade_refuses_to_guess() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert "No automatic downgrade" in source
    assert "duplicate audit" in source
