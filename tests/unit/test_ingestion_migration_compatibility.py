"""Regression tests for the ingestion/reference snapshot table name collision."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace


def _load_migration():
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0123_ingestion_core_tables.py"
    spec = importlib.util.spec_from_file_location("migration_0123", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_upgrade_keeps_reference_snapshots_separate_from_ingestion_table(monkeypatch):
    migration = _load_migration()
    fake_op = SimpleNamespace(
        execute=lambda statement: executed.append(str(statement)),
    )
    executed: list[str] = []
    monkeypatch.setattr(migration, "op", fake_op)

    migration.upgrade()

    assert any("CREATE TABLE IF NOT EXISTS ingestion_market_snapshots" in statement for statement in executed)


def test_repair_migration_recreates_ingestion_tables_on_an_existing_database(monkeypatch):
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0132_repair_ingestion_tables.py"
    spec = importlib.util.spec_from_file_location("migration_0132", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    executed: list[str] = []
    fake_op = SimpleNamespace(
        execute=lambda statement: executed.append(str(statement)),
    )
    monkeypatch.setattr(migration, "op", fake_op)

    migration.upgrade()

    assert any("CREATE TABLE IF NOT EXISTS trade_ticks" in statement for statement in executed)
    assert any("CREATE TABLE IF NOT EXISTS ingestion_market_snapshots" in statement for statement in executed)
