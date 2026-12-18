from __future__ import annotations

from pathlib import Path

MIGRATION = Path(__file__).parents[2] / "migrations" / "versions" / "0157_instrument_master.py"


def test_instrument_master_migration_is_additive() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision = "0157"' in source
    assert 'down_revision = "0156"' in source
    for field in ("l18", "l30", "l30_en", "isin", "code_12", "code_5", "code_4", "m_board", "cs_sub_id"):
        assert field in source
    assert "DROP TABLE" not in source
    assert "DROP COLUMN" not in source
    assert "No automatic downgrade" in source
