"""TDD contracts for replay-safe BrsApi intraday identity."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load_migration():
    path = ROOT / "migrations" / "versions" / "0142_intraday_source_key.py"
    spec = importlib.util.spec_from_file_location("migration_0142", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_adds_nullable_source_key_and_unique_index(monkeypatch):
    migration = _load_migration()
    executed: list[str] = []

    class FakeOp:
        def execute(self, statement, *args, **kwargs):
            executed.append(str(statement))

        def add_column(self, table, column):
            executed.append(f"ADD COLUMN {table.name}.{column.name}")

        def drop_column(self, table, column):
            executed.append(f"DROP COLUMN {table}.{column}")

    monkeypatch.setattr(migration, "op", FakeOp())
    migration.upgrade()

    assert any("source_key" in statement and "ADD COLUMN" in statement for statement in executed)
    assert any("CREATE UNIQUE INDEX" in statement and "source_key" in statement for statement in executed)


def test_migration_is_reversible(monkeypatch):
    migration = _load_migration()
    executed: list[str] = []

    class FakeOp:
        def execute(self, statement, *args, **kwargs):
            executed.append(str(statement))

        def add_column(self, table, column):
            executed.append(f"ADD COLUMN {table.name}.{column.name}")

        def drop_column(self, table, column):
            executed.append(f"DROP COLUMN {table}.{column}")

    monkeypatch.setattr(migration, "op", FakeOp())
    migration.downgrade()

    assert any("DROP INDEX" in statement and "source_key" in statement for statement in executed)
    assert any("DROP COLUMN" in statement and "source_key" in statement for statement in executed)
