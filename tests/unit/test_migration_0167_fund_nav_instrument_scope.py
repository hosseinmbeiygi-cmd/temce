from __future__ import annotations

from pathlib import Path

MIGRATION = (
    Path(__file__).parents[2]
    / "migrations"
    / "versions"
    / "0167_fund_nav_instrument_scope.py"
)


def test_fund_nav_scope_migration_is_nullable_and_does_not_guess_identity() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision = "0167"' in source
    assert 'down_revision = "0166"' in source
    assert "ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50) NULL" in source
    assert "REFERENCES instrument_master(id)" in source
    assert "UPDATE fund_nav_history" not in source.upper()
    assert "DROP TABLE" not in source.upper()
