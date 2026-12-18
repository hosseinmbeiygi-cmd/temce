from __future__ import annotations

from datetime import datetime, time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from brsapi.fund_nav_schedule import FundNavSession
from jobs.definitions.sync_jobs import SyncAlertedSymbolsJob


def _context() -> MagicMock:
    return MagicMock(job_name="SyncAlertedSymbolsJob")


@pytest.mark.asyncio
async def test_alerted_symbols_are_refreshed_every_cycle_during_market_hours() -> None:
    session = AsyncMock()
    service = AsyncMock()
    service.get_alerted_symbols.return_value = ["فولاد", "اهرم"]
    service.get_alerted_fund_symbols.return_value = ["اهرم"]
    service.sync_symbol_detail.side_effect = [
        SimpleNamespace(success=True, items_count=1, error=None),
        SimpleNamespace(success=True, items_count=1, error=None),
    ]
    service.sync_transactions.side_effect = [
        SimpleNamespace(success=True, items_count=2, error=None),
        SimpleNamespace(success=True, items_count=3, error=None),
    ]
    service.sync_candlesticks.side_effect = [
        SimpleNamespace(success=True, items_count=4, error=None),
        SimpleNamespace(success=True, items_count=5, error=None),
    ]

    with (
        patch("brsapi.client.get_client", new=AsyncMock(return_value=MagicMock())),
        patch("core.database.get_session") as get_session,
        patch("brsapi.services.sync_service.BrsApiSyncService", return_value=service),
        patch("jobs.definitions.sync_jobs.tehran_market_open_for_sync", return_value=True),
        patch("jobs.market_hours._now_tehran", return_value=datetime(2026, 12, 5, 10, 0)),
    ):
        get_session.return_value.__aiter__.return_value = [session]
        result = await SyncAlertedSymbolsJob().execute(_context())

    assert result.success is True
    assert result.data["symbols"] == ["فولاد", "اهرم"]
    assert service.sync_symbol_detail.await_args_list[0].args == (session, "فولاد")
    assert service.sync_symbol_detail.await_args_list[1].args == (session, "اهرم")
    assert service.sync_transactions.await_args_list[0].args == (session, "فولاد")
    assert service.sync_transactions.await_args_list[1].args == (session, "اهرم")
    assert service.sync_candlesticks.await_args_list[0].args == (session, "فولاد")
    assert service.sync_candlesticks.await_args_list[0].kwargs == {"candle_type": "1", "count": 120}
    assert service.sync_candlesticks.await_args_list[1].args == (session, "اهرم")


@pytest.mark.asyncio
async def test_alerted_symbols_are_not_requested_when_market_is_closed() -> None:
    session = AsyncMock()
    service = AsyncMock()
    service.get_alerted_symbols.return_value = ["فولاد"]
    service.get_alerted_fund_symbols.return_value = []

    with (
        patch("brsapi.client.get_client", new=AsyncMock(return_value=MagicMock())),
        patch("core.database.get_session") as get_session,
        patch("brsapi.services.sync_service.BrsApiSyncService", return_value=service),
        patch("jobs.definitions.sync_jobs.tehran_market_open_for_sync", return_value=False),
        patch("jobs.market_hours._now_tehran", return_value=datetime(2026, 12, 6, 14, 0)),
    ):
        get_session.return_value.__aiter__.return_value = [session]
        result = await SyncAlertedSymbolsJob().execute(_context())

    assert result.success is False
    assert result.data["skipped"] is True
    assert result.data["symbols"] == []
    service.sync_symbol_detail.assert_not_awaited()


@pytest.mark.asyncio
async def test_late_fixed_income_fund_is_refreshed_after_equity_close() -> None:
    session = AsyncMock()
    service = AsyncMock()
    service.get_alerted_symbols.return_value = ["فولاد", "اهرم"]
    service.get_alerted_fund_symbols.return_value = ["اهرم"]
    service.sync_symbol_detail.return_value = SimpleNamespace(success=True, items_count=1, error=None)
    service.sync_transactions.return_value = SimpleNamespace(success=True, items_count=1, error=None)
    service.sync_candlesticks.return_value = SimpleNamespace(success=True, items_count=1, error=None)

    with (
        patch("brsapi.client.get_client", new=AsyncMock(return_value=MagicMock())),
        patch("core.database.get_session") as get_session,
        patch("brsapi.services.sync_service.BrsApiSyncService", return_value=service),
        patch("jobs.definitions.sync_jobs.tehran_market_open_for_sync", return_value=False),
        patch("jobs.market_hours._now_tehran", return_value=datetime(2026, 12, 6, 14, 0)),
        patch("brsapi.fund_nav_schedule.load_fund_nav_sessions", return_value={
            "اهرم": FundNavSession(time(12, 30), time(18, 0)),
        }),
    ):
        get_session.return_value.__aiter__.return_value = [session]
        result = await SyncAlertedSymbolsJob().execute(_context())

    assert result.success is True
    assert result.data["symbols"] == ["اهرم"]
    service.sync_symbol_detail.assert_awaited_once_with(session, "اهرم")
