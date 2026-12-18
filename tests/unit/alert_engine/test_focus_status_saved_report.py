"""A malformed saved report must not take valid sibling symbols offline."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.alert_engine import focus

NOW = datetime(2026, 12, 8, 8, tzinfo=UTC)
CODE_A = "37281199178613855"
CODE_B = "46348559193224090"
GOOD = {"state": "fresh", "as_of": NOW.isoformat(), "source": "tsetmc"}
UNVERIFIED = {"state": "unverified", "as_of": None, "source": None}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        [1],
        1,
        "invalid object",
        {"coverage": ["invalid object"]},
        {"coverage": {"quote": ["invalid object"]}},
        {"coverage": {"quote": {"status": "valid", "as_of": [NOW.isoformat()]}}},
    ],
)
async def test_status_isolates_malformed_saved_report(monkeypatch, bad):
    valid = {"coverage": {"quote": {
        "status": "valid", "as_of": NOW.isoformat(), "provider": "tsetmc",
    }}}
    universe = AsyncMock(return_value=[
        focus.FocusSymbol("first", CODE_A, CODE_A, "stock"),
        focus.FocusSymbol("second", CODE_B, CODE_B, "stock"),
    ])
    monkeypatch.setattr(focus, "focus_universe", universe)
    expiry = NOW + timedelta(minutes=5)
    rows = [
        ("mon-a", "first", CODE_A, "stock", "active", json.dumps(bad), expiry, True),
        ("mon-b", "second", CODE_B, "stock", "active", json.dumps(valid), expiry, True),
    ]
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(all=lambda: rows)))

    items = await focus.status_items(session, user_id="owner", tenant_id="private", now=NOW)

    universe.assert_awaited_once_with(session, user_id="owner", tenant_id="private")
    assert [item["instrument_id"] for item in items] == [CODE_A, CODE_B]
    assert items[0]["datasets"]["quote"] == UNVERIFIED
    assert items[1]["datasets"]["quote"] == GOOD


def test_missing_and_stale_states_are_distinct_from_malformed_data():
    report = {"coverage": {
        "quote": {"status": "stale", "as_of": NOW.isoformat(), "provider": "tsetmc"},
        "history": {"status": "missing"},
    }}
    datasets = focus.pack_datasets(report, now=NOW, expires=False)
    assert datasets["quote"] == {**GOOD, "state": "stale"}
    assert datasets["daily"]["state"] == "unavailable"
