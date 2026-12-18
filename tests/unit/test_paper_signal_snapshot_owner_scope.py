from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

from models.paper_trading import PaperSignalSnapshotModel


def _load_migration():
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0152_paper_signal_snapshot_owner.py"
    spec = importlib.util.spec_from_file_location("migration_0152", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_paper_signal_snapshot_owner_is_nullable_for_legacy_public_rows() -> None:
    column = PaperSignalSnapshotModel.__table__.c.user_id

    assert column.nullable is True
    assert column.index is True


def test_paper_signal_snapshot_scope_migration_is_additive_and_reversible(monkeypatch) -> None:
    migration = _load_migration()
    executed: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=lambda statement: executed.append(str(statement))))

    migration.upgrade()
    upgrade_sql = "\n".join(executed)
    assert migration.revision == "0152"
    assert migration.down_revision == "0151"
    assert "ADD COLUMN IF NOT EXISTS user_id" in upgrade_sql
    assert "ix_paper_signal_snapshots_user_id" in upgrade_sql

    executed.clear()
    migration.downgrade()
    downgrade_sql = "\n".join(executed)
    assert "DROP INDEX IF EXISTS ix_paper_signal_snapshots_user_id" in downgrade_sql
    assert "DROP COLUMN IF EXISTS user_id" in downgrade_sql
