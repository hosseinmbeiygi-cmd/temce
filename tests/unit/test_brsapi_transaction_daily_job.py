from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from brsapi.jobs.registry import BRsAPI_SYNC_JOBS, BrsApiJobRegistry
from brsapi.services.sync_service import SyncReport


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def __iter__(self):
        return iter(self.rows)


class _Session:
    def __init__(self, symbols):
        self.symbols = symbols
        self.commit = AsyncMock()

    async def execute(self, statement):
        return _Rows([(symbol,) for symbol in self.symbols])


def _service():
    service = AsyncMock()
    service.sync_all_symbols_by_types = AsyncMock(return_value=[
        SyncReport(endpoint="/Tsetmc/AllSymbols.php", success=True, items_count=4)
        for _ in range(5)
    ])
    service.sync_transactions = AsyncMock(
        side_effect=lambda _session, symbol: SyncReport(
            endpoint="/Tsetmc/Transaction.php", success=True, items_count=len(symbol)
        )
    )
    return service


@pytest.mark.asyncio
async def test_transaction_daily_backfill_processes_all_symbols_when_unlimited(monkeypatch):
    import brsapi.jobs.registry as registry_module

    monkeypatch.setattr(registry_module, "_is_tehran_weekend", lambda: False)
    monkeypatch.setattr(registry_module.brsapi_settings, "transaction_req_delay", 0)
    registry = BrsApiJobRegistry()
    session = _Session(["فولاد", "فملی", "شپنا"])
    service = _service()

    report = await registry._run_transactions_all(session, service, max_symbols=0)

    assert report is not None
    assert report.success is True
    assert report.items_count == len("فولاد") + len("فملی") + len("شپنا")
    assert len(service.sync_transactions.await_args_list) == 3
    service.sync_all_symbols_by_types.assert_awaited_once()


def test_transaction_daily_job_is_registered_after_market_close():
    job = next(job for job in BRsAPI_SYNC_JOBS if job.name == "brsapi_transactions_all")

    assert job.cron == "0 15 * * *"
    assert job.market_hours_only is False
