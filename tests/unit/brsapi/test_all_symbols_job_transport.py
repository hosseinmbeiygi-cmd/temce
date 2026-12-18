"""Offline proof that the real AllSymbols job entry makes five HTTP requests.

The transport is local and counted.  The production job class and the real
BrsApi client/sync pipeline are exercised; only the database repositories are
replaced with in-memory fakes so this test cannot write a database.
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx

from brsapi.client import BrsApiClient
from brsapi.services.sync_service import BrsApiSyncService
from jobs.job_context import JobContext


class _FakeSyncLog:
    def __init__(self, session) -> None:
        self.session = session

    async def record(self, **kwargs):
        return SimpleNamespace(**kwargs)


class _FakeRawPayload:
    def __init__(self, session) -> None:
        self.session = session

    async def store(self, **kwargs):
        return SimpleNamespace(**kwargs)


class _FakeBulkRepository:
    def __init__(self, session, model_class) -> None:
        self.session = session
        self.model_class = model_class

    async def bulk_insert(self, records, **kwargs):
        self.records = records
        return len(records)


class _FakeSession:
    def __init__(self) -> None:
        self.commits = 0

    def add(self, _entry) -> None:
        return None

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        return None


class _FakeLimiter:
    _daily_limit = 10_000
    _five_min_limit = 10_000
    _fail_fast = True

    def configure(self, *_args, **_kwargs) -> None:
        return None


class _FakeGovernor:
    async def check_allowed(self, *_args, **_kwargs) -> None:
        return None

    async def acquire(self, *_args, **_kwargs) -> None:
        return None

    async def report_ok(self) -> None:
        return None


async def test_all_symbols_job_entry_fetches_all_five_market_types(monkeypatch) -> None:
    import brsapi.client as client_module
    import brsapi.services.sync_service as sync_module
    from jobs.definitions.brsapi_jobs import BrsApiAllSymbolsJob

    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        assert request.url.path == "/Tsetmc/AllSymbols.php"
        assert request.url.params["type"] in {"1", "2", "3", "4", "5"}
        return httpx.Response(
            200,
            json=[
                {
                    "id": "ins-1",
                    "l18": f"فملی{request.url.params['type']}",
                    "l30": "ملی صنایع مس ایران",
                    "isin": "IRX1TEST0001",
                    "pl": 1000,
                    "pc": 990,
                    "tvol": 10,
                    "tval": 10000,
                }
            ],
        )

    transport = httpx.MockTransport(handler)
    client = BrsApiClient(
        api_key="test",
        base_url="http://test.local",
        rate_limiter=_FakeLimiter(),
        budget_governor=_FakeGovernor(),
    )
    client._client = httpx.AsyncClient(transport=transport)
    monkeypatch.setattr(client_module.brsapi_settings, "enabled", True)

    session = _FakeSession()
    real_service = BrsApiSyncService(client=client)
    real_service._ensure_repos = lambda _session: (
        _FakeSyncLog(session),
        _FakeRawPayload(session),
    )

    def service_factory(*, client):
        assert client is not None
        return real_service

    async def session_stream():
        yield session

    monkeypatch.setattr(sync_module, "BrsApiSyncService", service_factory)
    monkeypatch.setattr(sync_module, "BulkUpsertRepository", _FakeBulkRepository)

    import core.database as database_module

    monkeypatch.setattr(database_module, "get_session", session_stream)

    try:
        result = await BrsApiAllSymbolsJob().execute(
            JobContext(job_id="test", job_name="brsapi_all_symbols")
        )
    finally:
        await client.stop()

    assert result.success is True
    assert result.data["items"] == 5
    assert calls["count"] == 5
    assert session.commits == 10
