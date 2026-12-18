"""Fund sync rotation: use the platform's fund table, not a stale catalog."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from domain.instruments.symbol_catalog import KNOWN_FUND_SYMBOLS
from services.fund_sync_service import FundSyncService


class _OkSession:
    def __init__(self, symbols: list[str]) -> None:
        self.symbols = symbols

    async def execute(self, statement, params=None):  # noqa: ANN001
        return [(s,) for s in self.symbols]


class _BrokenSession:
    async def execute(self, statement, params=None):  # noqa: ANN001
        raise RuntimeError("db down")


def _service(session) -> FundSyncService:  # noqa: ANN001
    return FundSyncService(
        fund_service=SimpleNamespace(_session=session),
        brsapi=SimpleNamespace(),
    )


def test_symbols_due_for_sync_uses_db_rows():
    service = _service(_OkSession(["آگاس", "پارتین"]))
    assert asyncio.run(service._symbols_due_for_sync()) == ["آگاس", "پارتین"]


def test_symbols_due_for_sync_falls_back_to_catalog_on_error():
    service = _service(_BrokenSession())
    assert asyncio.run(service._symbols_due_for_sync()) == list(KNOWN_FUND_SYMBOLS)


def test_add_job_uses_stable_id_and_name():
    from unittest.mock import MagicMock

    from apps.scheduler.app import SchedulerApp

    app = SchedulerApp()
    app.scheduler.add_job = MagicMock()  # type: ignore[method-assign]

    app.add_job("SyncCodalJob", trigger="interval", minutes=30)

    _, kwargs = app.scheduler.add_job.call_args
    assert kwargs["id"] == "SyncCodalJob"
    assert kwargs["name"] == "SyncCodalJob"
    assert kwargs["minutes"] == 30
