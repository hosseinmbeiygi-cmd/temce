from __future__ import annotations

import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from services.alert_engine import data, engine
from services.alert_engine.settings import FreshnessPolicy


def _load_migration():
    path = Path(__file__).parents[2] / "migrations" / "versions" / "0143_durable_data_gap_state.py"
    spec = importlib.util.spec_from_file_location("migration_0143", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_durable_gap_migration_is_additive_and_reversible(monkeypatch: pytest.MonkeyPatch) -> None:
    migration = _load_migration()
    executed: list[str] = []
    monkeypatch.setattr(migration, "op", SimpleNamespace(execute=lambda statement: executed.append(str(statement))))

    migration.upgrade()
    upgrade_sql = "\n".join(executed)

    assert migration.revision == "0143"
    assert migration.down_revision == "0142"
    assert "ADD COLUMN IF NOT EXISTS status" in upgrade_sql
    assert "last_valid_at" in upgrade_sql
    assert "healed_through" in upgrade_sql
    assert "idx_data_gaps_symbol_status" in upgrade_sql

    executed.clear()
    migration.downgrade()
    downgrade_sql = "\n".join(executed)
    assert "DROP INDEX IF EXISTS idx_data_gaps_symbol_status" in downgrade_sql
    assert "DROP COLUMN IF EXISTS status" in downgrade_sql


class _Result:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self.rows = rows

    def mappings(self) -> _Result:
        return self

    def all(self) -> list[dict[str, object]]:
        return self.rows


class _Session:
    def __init__(self, result: _Result | None = None, error: Exception | None = None) -> None:
        self.result = result or _Result([])
        self.error = error
        self.statements: list[str] = []

    async def execute(self, statement, _params=None):
        self.statements.append(str(statement))
        if self.error:
            raise self.error
        return self.result


@pytest.mark.asyncio
async def test_load_data_gap_returns_suspended_state_from_database(monkeypatch: pytest.MonkeyPatch) -> None:
    resumed = datetime(2026, 12, 4, 9, 5, tzinfo=UTC)
    rows = [{
        "status": "healing",
        "reason": "historical catch-up pending",
        "last_valid_at": datetime(2026, 12, 4, 9, 0),
        "resumed_at": resumed,
        "healed_through": None,
    }]

    async def fake_rows_by_symbol(*_args, **_kwargs):
        return rows

    monkeypatch.setattr(data, "_rows_by_symbol", fake_rows_by_symbol)

    state = await data.load_data_gap_state(object(), "فملی")

    assert state["status"] == "healing"
    assert state["reason"] == "historical catch-up pending"
    assert state["resumed_at"] == resumed


@pytest.mark.asyncio
async def test_load_data_gap_is_clear_when_no_open_gap_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_rows_by_symbol(*_args, **_kwargs):
        return []

    monkeypatch.setattr(data, "_rows_by_symbol", fake_rows_by_symbol)
    state = await data.load_data_gap_state(object(), "فملی")

    assert state == {"status": "clear", "reason": None, "last_valid_at": None,
                    "resumed_at": None, "healed_through": None}


@pytest.mark.asyncio
async def test_load_data_gap_uses_latest_row_across_symbol_spellings(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_rows_by_symbol(*_args, **_kwargs):
        return [
            {"id": 10, "status": "open", "reason": "old", "last_valid_at": None,
             "resumed_at": None, "healed_through": None},
            {"id": 11, "status": "healing", "reason": "new", "last_valid_at": None,
             "resumed_at": None, "healed_through": None},
        ]

    monkeypatch.setattr(data, "_rows_by_symbol", fake_rows_by_symbol)
    state = await data.load_data_gap_state(object(), "فملی")

    assert state["status"] == "healing"
    assert state["reason"] == "new"


@pytest.mark.asyncio
async def test_gap_state_read_failure_is_unknown_and_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_rows_by_symbol(*_args, **_kwargs):
        return None

    monkeypatch.setattr(data, "_rows_by_symbol", fake_rows_by_symbol)
    state = await data.load_data_gap_state(object(), "فملی")

    assert state["status"] == "unknown"
    assert "unavailable" in state["reason"]


@pytest.mark.asyncio
async def test_collect_carries_persisted_gap_state_into_engine_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_gap_state(*_args, **_kwargs):
        return {"status": "healing", "reason": "catch-up pending", "last_valid_at": None,
                "resumed_at": None, "healed_through": None}

    async def no_snapshot(*_args, **_kwargs):
        return None

    async def no_closes(*_args, **_kwargs):
        return [], None

    async def no_disclosures(*_args, **_kwargs):
        return []

    monkeypatch.setattr(data, "load_data_gap_state", fake_gap_state)
    monkeypatch.setattr(data, "load_snapshot", no_snapshot)
    monkeypatch.setattr(data, "load_closes", no_closes)
    monkeypatch.setattr(data, "load_disclosures", no_disclosures)

    out = await data.collect(
        object(), {"symbol": "فملی", "modules": []},
        FreshnessPolicy(), datetime(2026, 12, 4, 9, 5, tzinfo=UTC), True,
    )

    assert out["data_gap"]["status"] == "healing"
    assert out["data_gap"]["reason"] == "catch-up pending"


def test_engine_maps_unhealed_gap_to_fail_closed_decision_context() -> None:
    assert engine.data_gap_decision_context({"status": "healing", "reason": "catch-up pending"}) == {
        "data_gap_suspended": True,
        "data_gap_reason": "catch-up pending",
    }
    assert engine.data_gap_decision_context({"status": "clear", "reason": None}) == {
        "data_gap_suspended": False,
        "data_gap_reason": None,
    }
