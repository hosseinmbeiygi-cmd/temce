"""Contract test for the symbol-relation table migration."""

from __future__ import annotations

from pathlib import Path

MIGRATION = Path(__file__).parents[2] / "migrations" / "versions" / "0155_symbol_relations.py"


def test_symbol_relations_migration_is_additive_and_non_destructive() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision = "0155"' in source
    assert 'down_revision = "0154"' in source
    assert "op.create_table" in source
    assert '"symbol_relations"' in source
    assert "op.drop_table" not in source
    assert "No automatic downgrade" in source
