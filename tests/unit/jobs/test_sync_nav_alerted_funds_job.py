from __future__ import annotations

from datetime import datetime, time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from brsapi.fund_nav_schedule import FundNavSession
from jobs.definitions.sync_jobs import SyncNavAlertedFundsJob


def _context() -> MagicMock:
    return MagicMock(job_name="SyncNavAlertedFundsJob")


@pytest.mark.asyncio
async def test_alerted_fund_is_refreshed_with_force_refresh_in_its_open_session() -> None:
    session = AsyncMock()
    service = AsyncMock()
    service.get_alerted_fund_symbols.return_value = ["صندوق_دیر", "سهام"]
    service.sync_nav_all.return_value = SimpleNamespace(
        success=True, items_count=1, error=None
    )

    with (
        patch("brsapi.client.get_client", new=AsyncMock(return_value=MagicMock())),
        patch("core.database.get_session") as get_session,
        patch("brsapi.services.sync_service.BrsApiSyncService", return_value=service),
        patch("brsapi.fund_nav_schedule.load_fund_nav_sessions", return_value={
            "صندوق_دیر": FundNavSession(time(12, 30), time(18, 0)),
        }),
        patch("brsapi.fund_nav_schedule.is_market_holiday_calendar_verified", return_value=True),
        patch("jobs.market_hours._now_tehran", return_value=datetime(2026, 12, 5, 13, 0)),
    ):
        get_session.return_value.__aiter__.return_value = [session]
        result = await SyncNavAlertedFundsJob().execute(_context())

    assert result.skipped is False
    service.sync_nav_all.assert_awaited_once_with(
        session,
        symbols=["صندوق_دیر"],
        sleep_seconds=11.0,
        force_refresh=True,
    )


@pytest.mark.asyncio
async def test_alerted_fund_is_not_requested_outside_its_session() -> None:
    session = AsyncMock()
    service = AsyncMock()
    service.get_alerted_fund_symbols.return_value = ["صندوق_دیر"]

    with (
        patch("brsapi.client.get_client", new=AsyncMock(return_value=MagicMock())),
        patch("core.database.get_session") as get_session,
        patch("brsapi.services.sync_service.BrsApiSyncService", return_value=service),
        patch("brsapi.fund_nav_schedule.load_fund_nav_sessions", return_value={
            "صندوق_دیر": FundNavSession(time(12, 30), time(18, 0)),
        }),
        patch("brsapi.fund_nav_schedule.is_market_holiday_calendar_verified", return_value=True),
        patch("jobs.market_hours._now_tehran", return_value=datetime(2026, 12, 5, 10, 0)),
    ):
        get_session.return_value.__aiter__.return_value = [session]
        result = await SyncNavAlertedFundsJob().execute(_context())

    assert result.success is False
    assert result.skipped is True
    service.sync_nav_all.assert_not_awaited()
