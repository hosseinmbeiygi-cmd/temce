from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

from models.paper_trading import PaperEquityModel


def _load_migration():
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0144_paper_equity_user_scope.py"
    spec = importlib.util.spec_from_file_location("migration_0144", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_paper_equity_model_has_nullable_owner_for_legacy_rows() -> None:
    column = PaperEquityModel.__table__.c.user_id

    assert column.nullable is True
    assert column.index is True


def test_paper_equity_scope_migration_is_additive_and_reversible(monkeypatch) -> None:
    migration = _load_migration()
    executed: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=lambda statement: executed.append(str(statement))))

    migration.upgrade()
    upgrade_sql = "\n".join(executed)
    assert migration.revision == "0144"
    assert migration.down_revision == "0143"
    assert "ADD COLUMN IF NOT EXISTS user_id" in upgrade_sql
    assert "uq_paper_equity_user_date" in upgrade_sql

    executed.clear()
    migration.downgrade()
    downgrade_sql = "\n".join(executed)
    assert "DROP INDEX IF EXISTS uq_paper_equity_user_date" in downgrade_sql
    assert "DROP COLUMN IF EXISTS user_id" in downgrade_sql
