"""Validate each status row without consuming another row's instrument proof."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.alert_engine import focus

NOW = datetime(2026, 12, 8, 8, tzinfo=UTC)
CODE = "37281199178613855"
MASTER = "\u06cc\u06a9"
EQUIVALENT = "\u064a\u0643"


async def _read(monkeypatch, rows):
    scope = AsyncMock(return_value=[focus.FocusSymbol(MASTER, CODE, CODE, "stock")])
    monkeypatch.setattr(focus, "focus_universe", scope)

    async def execute(stmt):
        # Simulate only the columns selected by the actual status read.
        includes_supported = "supported" in stmt.selected_columns
        return SimpleNamespace(all=lambda: [
            (key, symbol, CODE, category, "active",
             {"coverage": {"quote": {"status": "valid", "as_of": NOW.isoformat(), "provider": source}}},
             NOW + timedelta(minutes=5), *((supported,) if includes_supported else ()))
            for key, symbol, category, supported, source in rows
        ])

    session = SimpleNamespace(execute=AsyncMock(side_effect=execute))
    items = await focus.status_items(session, user_id="owner", tenant_id="private", now=NOW)
    scope.assert_awaited_once_with(session, user_id="owner", tenant_id="private")
    return items


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("symbol", "category", "supported"),
    [("wrong-ticker", "stock", True), (MASTER, "option", True), (MASTER, "stock", False)],
)
async def test_unverified_monitor_does_not_claim_or_consume_valid_scope(monkeypatch, symbol, category, supported):
    bad, good = await _read(monkeypatch, [
        ("wrong", symbol, category, supported, "brsapi"),
        ("right", EQUIVALENT, "stock", True, "tsetmc"),
    ])
    assert (bad["instrument_id"], bad["status"], bad["datasets"]["quote"]["source"]) == (None, "unverified", None)
    assert (good["instrument_id"], good["datasets"]["quote"]["source"]) == (CODE, "tsetmc")


@pytest.mark.asyncio
async def test_both_verified_spellings_keep_their_own_reports_without_extra_pending_row(monkeypatch):
    rows = await _read(monkeypatch, [
        ("persian", MASTER, "stock", True, "brsapi"),
        ("arabic", EQUIVALENT, "stock", True, "tsetmc"),
    ])
    assert [r["instrument_id"] for r in rows] == [CODE, CODE]
    assert [r["datasets"]["quote"]["source"] for r in rows] == ["brsapi", "tsetmc"]


@pytest.mark.asyncio
async def test_unverified_active_monitor_does_not_hide_pending_threshold_scope(monkeypatch):
    rows = await _read(monkeypatch, [("wrong", MASTER, "stock", False, "brsapi")])
    assert [(r["instrument_id"], r["status"]) for r in rows] == [(None, "unverified"), (CODE, "pending")]
