from __future__ import annotations

from pathlib import Path

MIGRATION = Path("migrations/versions/0168_billing_event_tenant_scope.py")


def test_billing_event_scope_migration_is_additive_and_reversible() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert 'revision = "0168"' in source
    assert 'down_revision = "0167"' in source
    assert "ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50) NULL" in source
    assert "fk_billing_events_tenant_id" in source
    assert "ix_billing_events_tenant_id" in source
    assert "DROP TABLE" not in source.upper()
    assert "DELETE FROM" not in source.upper()
    assert "TRUNCATE" not in source.upper()
    assert "DROP COLUMN IF EXISTS tenant_id" in source
