"""Contract test for additive indexes required by current ORM metadata."""

from __future__ import annotations

from pathlib import Path

MIGRATION = Path(__file__).parents[2] / "migrations" / "versions" / "0156_model_indexes.py"


def test_model_index_migration_is_additive() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision = "0156"' in source
    assert 'down_revision = "0155"' in source
    assert "ix_entitlement_grants_tenant_id" in source
    assert "ix_paper_signal_snapshots_symbol" in source
    assert "ix_trades_symbol_date" in source
    assert "op.drop_index" not in source
    assert "No automatic downgrade" in source
