from __future__ import annotations

from pathlib import Path

MIGRATION = (
    Path(__file__).parents[2]
    / "migrations"
    / "versions"
    / "0166_data_gap_instrument_scope.py"
)


def test_data_gap_instrument_scope_migration_is_nullable_and_no_backfill() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision = "0166"' in source
    assert 'down_revision = "0165"' in source
    assert "ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50) NULL" in source
    assert "REFERENCES instrument_master(id)" in source
    assert "UPDATE data_gaps" not in source.upper()
    assert "DROP TABLE" not in source.upper()
