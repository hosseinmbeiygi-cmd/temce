"""Regression for copying dated execution provenance into ``quotes``."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jobs.definitions.sync_jobs import SyncSnapshotsToQuotesJob
from jobs.job_context import JobContext


def _ctx() -> JobContext:
    return JobContext(job_id="job_quote_provenance", job_name="SyncSnapshotsToQuotesJob", params={})


@pytest.mark.asyncio
async def test_sync_copies_symbol_state_and_classifies_locked_queue() -> None:
    mapping = {
        "symbol": "نماد",
        "ins_id": "ins-1",
        "price_close": 105.0,
        "price_first": 105.0,
        "price_max": 105.0,
        "price_min": 105.0,
        "price_last": 105.0,
        "price_last_change": 0.0,
        "price_last_change_pct": 0.0,
        "price_yesterday": 100.0,
        "trade_volume": 1000,
        "trade_value": 105000.0,
        "trade_count": 20,
        "bid_price_1": 105.0,
        "bid_volume_1": 5000,
        "ask_price_1": 0.0,
        "ask_volume_1": 0,
        "time": "12:30:00",
        "fetched_at": datetime(2026, 12, 6, 9, 0, tzinfo=UTC),
        "market_state": "مجاز",
        "market_state_fetched_at": datetime(2026, 12, 6, 8, 59, tzinfo=UTC),
        "price_lowest_allowed": 95.0,
        "price_highest_allowed": 105.0,
    }
    select_result = MagicMock()
    select_result.fetchall.return_value = [SimpleNamespace(_mapping=mapping)]
    calls: list[tuple[str, object]] = []

    async def execute(statement, params=None):
        calls.append((str(statement), params))
        return select_result if len(calls) == 1 else MagicMock()

    session = MagicMock()
    session.execute = AsyncMock(side_effect=execute)
    session.commit = AsyncMock()
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)

    with patch("core.database.async_session_factory", factory):
        result = await SyncSnapshotsToQuotesJob().execute(_ctx())

    assert result.success
    assert result.data["copied"] == 1
    assert "brsapi_symbol_details" in calls[0][0]
    assert "(d.updated_at AT TIME ZONE 'UTC') <= s.fetched_at" in calls[0][0]
    batch = calls[1][1]
    assert isinstance(batch, list) and len(batch) == 1
    assert batch[0]["market_state"] == "مجاز"
    assert batch[0]["execution_status"] == "locked_buy_queue"
    assert batch[0]["execution_status_source"] == "tsetmc_symbol_detail+all_symbols_orderbook"
    assert batch[0]["execution_status_at"] == datetime(2026, 12, 6, 8, 59)
