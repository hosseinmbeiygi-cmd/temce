from __future__ import annotations

from pathlib import Path


def test_audit_log_exposes_nullable_tenant_scope_for_legacy_rows() -> None:
    from models.audit_log import AuditLogModel

    column = AuditLogModel.__table__.c.tenant_id
    assert column.nullable is True
    assert column.type.length == 50
    assert any(set(index.columns.keys()) == {"tenant_id"} for index in AuditLogModel.__table__.indexes)


def test_audit_tenant_scope_migration_is_additive() -> None:
    migration = Path(__file__).parents[2] / "migrations" / "versions" / "0165_audit_log_tenant_scope.py"
    source = migration.read_text(encoding="utf-8")

    assert "down_revision = \"0164\"" in source
    assert "ADD COLUMN IF NOT EXISTS tenant_id" in source
    assert "DROP TABLE" not in source.upper()
