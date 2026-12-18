from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace


def _load_migration():
    path = Path(__file__).parents[3] / "migrations" / "versions" / "0150_entitlement_operation_idempotency.py"
    spec = importlib.util.spec_from_file_location("migration_0150", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_entitlement_operation_migration_is_additive_and_reversible(monkeypatch) -> None:
    migration = _load_migration()
    executed: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=lambda statement: executed.append(str(statement))))

    migration.upgrade()
    upgrade_sql = "\n".join(executed)
    assert migration.revision == "0150"
    assert migration.down_revision == "0149"
    assert "CREATE TABLE IF NOT EXISTS entitlement_operations" in upgrade_sql
    assert "uq_entitlement_operations_tenant_operator_key" in upgrade_sql
    assert "request_hash" in upgrade_sql
    assert "grant_ids" in upgrade_sql

    executed.clear()
    migration.downgrade()
    downgrade_sql = "\n".join(executed)
    assert "DROP TABLE IF EXISTS entitlement_operations" in downgrade_sql
