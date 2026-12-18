from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

from models.compare import CompareResultModel


def _load_migration():
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0145_compare_result_user_scope.py"
    spec = importlib.util.spec_from_file_location("migration_0145", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_compare_result_has_nullable_owner_for_legacy_rows() -> None:
    column = CompareResultModel.__table__.c.user_id

    assert column.nullable is True
    assert column.index is True


def test_compare_result_has_nullable_tenant_for_legacy_rows() -> None:
    column = CompareResultModel.__table__.c.tenant_id

    assert column.nullable is True
    assert column.index is True


def test_compare_result_scope_migration_is_reversible(monkeypatch) -> None:
    migration = _load_migration()
    executed: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=lambda statement: executed.append(str(statement))))

    migration.upgrade()
    assert migration.revision == "0145"
    assert migration.down_revision == "0144"
    assert "ADD COLUMN IF NOT EXISTS user_id" in "\n".join(executed)
    assert "ix_compare_results_user_id" in "\n".join(executed)

    executed.clear()
    migration.downgrade()
    assert "DROP COLUMN IF EXISTS user_id" in "\n".join(executed)
