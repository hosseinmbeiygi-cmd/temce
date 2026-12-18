from __future__ import annotations

from pathlib import Path

MIGRATION = Path(__file__).parents[2] / "migrations" / "versions" / "0164_instrument_identity_links.py"


def test_identity_links_migration_is_additive_and_auditable() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert "DROP TABLE" not in source.upper()
    assert "instrument_identity_links" in source
    assert "instrument_master" in source
    assert "legacy_table" in source
    assert "match_method" in source
    assert "No automatic downgrade" in source

