"""Contract tests for the no-key Iranian gold/currency provider."""

from __future__ import annotations

from unittest.mock import AsyncMock

import httpx
import pytest

from brsapi.providers.iran_rates import IranMarketProvider, IranRatesProvider, NerkhAraProvider
from brsapi.services.sync_service import BrsApiSyncService
from brsapi.sync_report import SyncReport


def _payload() -> dict:
    return {
        "api": "nerkhara/v1",
        "generated_utc": "2026-12-13T06:22:32Z",
        "items": [
            {
                "id": "gold-18k",
                "family": "gold",
                "name": {"en": "18K gold, 1 g", "fa": "طلای ۱۸ عیار"},
                "unit": "IRT",
                "price": 123456789.0,
                "change_pct": 0.4,
                "updated_utc": "2026-12-13T06:21:48Z",
                "stale": False,
            },
            {
                "id": "gold-mesghal",
                "family": "gold",
                "name": {"en": "Melted gold, mesghal", "fa": "طلای آب‌شده"},
                "unit": "IRT",
                "price": 534567890.0,
                "change_pct": -0.2,
                "updated_utc": "2026-12-13T06:21:48Z",
                "stale": False,
            },
            {
                "id": "usd",
                "family": "currency",
                "name": {"en": "US dollar", "fa": "دلار آزاد"},
                "unit": "IRT",
                "price": 289175.0,
                "change_pct": -0.63,
                "updated_utc": "2026-12-13T06:21:48Z",
                "stale": False,
            },
        ],
    }


@pytest.mark.asyncio
async def test_nerkhara_provider_maps_iranian_rates_without_unit_conversion() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/latest.json"
        return httpx.Response(200, json=_payload())

    provider = NerkhAraProvider(transport=httpx.MockTransport(handler))
    rows = await provider.fetch_rows()

    assert {row["symbol"] for row in rows} == {"gold-18k", "gold-mesghal", "usd"}
    gold = next(row for row in rows if row["symbol"] == "gold-18k")
    usd = next(row for row in rows if row["symbol"] == "usd")
    assert gold["section"] == "gold"
    assert gold["price"] == 123456789.0
    assert gold["unit"] == "IRT"
    assert usd["section"] == "currency"
    assert usd["price"] == 289175.0
    assert '"provider": "nerkhara"' in gold["raw_json"]


@pytest.mark.asyncio
async def test_nerkhara_provider_rejects_malformed_payload() -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": {"usd": 1}})

    provider = NerkhAraProvider(transport=httpx.MockTransport(handler))
    with pytest.raises(ValueError, match="items"):
        await provider.fetch_rows()


@pytest.mark.asyncio
async def test_gold_currency_pro_routes_iranian_sections_to_local_provider() -> None:
    class FakeSyncLog:
        async def record(self, **_kwargs):
            return None

    class FakeRawPayload:
        pass

    class FailedProviderResponse:
        success = False
        error = "provider unavailable"

    service = BrsApiSyncService()
    local_report = SyncReport(
        endpoint="NerkhAra/gold",
        success=True,
        outcome="success",
        items_count=2,
    )
    service.sync_iran_rates = AsyncMock(return_value=[local_report])  # type: ignore[method-assign]
    service._ensure_repos = lambda _session: (FakeSyncLog(), FakeRawPayload())  # type: ignore[method-assign]

    class FakeClient:
        async def fetch(self, *_args, **_kwargs):
            return FailedProviderResponse()

    service._ensure_client = AsyncMock(return_value=FakeClient())  # type: ignore[method-assign]

    reports = await service.sync_gold_currency_pro(object(), sections="gold,currency")

    service.sync_iran_rates.assert_awaited_once()
    assert reports == [local_report]


@pytest.mark.asyncio
async def test_iran_rates_provider_falls_back_to_public_archive() -> None:
    async def primary_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "unavailable"})

    async def fallback_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/data/popular.json")
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "symbol": "USD_IRR_FREE",
                        "name": "دلار آزاد",
                        "price": 289000,
                        "currency": "IRT",
                        "timestamp_tehran": "2026-12-13T09:00:00+03:30",
                        "stale": False,
                    }
                ]
            },
        )

    primary = NerkhAraProvider(transport=httpx.MockTransport(primary_handler))
    fallback = IranMarketProvider(transport=httpx.MockTransport(fallback_handler))
    rows = await IranRatesProvider(primary=primary, fallback=fallback).fetch_rows()

    assert rows[0]["symbol"] == "USD_IRR_FREE"
    assert rows[0]["section"] == "currency"
    assert '"provider": "iran_market"' in rows[0]["raw_json"]


@pytest.mark.asyncio
async def test_sync_iran_rates_stores_only_requested_sections(monkeypatch) -> None:
    class FakeSession:
        def __init__(self) -> None:
            self.commits = 0

        async def flush(self):
            return None

        async def commit(self):
            self.commits += 1

        async def rollback(self):
            return None

    class FakeSyncLog:
        def __init__(self) -> None:
            self.records = []

        async def record(self, **kwargs):
            self.records.append(kwargs)

    class FakeRawPayload:
        pass

    class FakeRepo:
        deleted = []
        inserted = []
        models = []

        def __init__(self, _session, model) -> None:
            self.models.append(model)

        async def delete_where(self, column, value):
            self.deleted.append((column, value))

        async def bulk_insert(self, rows):
            self.inserted.extend(rows)
            return len(rows)

    class FakeProvider:
        async def fetch_rows(self):
            return [
                {"section": "gold", "symbol": "gold-18k", "price": 1},
                {"section": "currency", "symbol": "usd", "price": 2},
            ]

    sync_log = FakeSyncLog()
    monkeypatch.setattr("brsapi.services.sync_service.BulkUpsertRepository", FakeRepo)
    service = BrsApiSyncService()
    service._ensure_repos = lambda _session: (sync_log, FakeRawPayload())  # type: ignore[method-assign]

    reports = await service.sync_iran_rates(FakeSession(), sections="gold", provider=FakeProvider())

    assert reports[0].success is True
    assert reports[0].items_count == 1
    assert FakeRepo.deleted == [("section", "gold")]
    assert [row["symbol"] for row in FakeRepo.inserted] == ["gold-18k"]
    assert FakeRepo.models[0].__tablename__ == "brsapi_gold_currency_pro_prices"


@pytest.mark.asyncio
async def test_provider_ignores_stale_environment_proxy(monkeypatch) -> None:
    calls = []

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"items": []}

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, *_args, **_kwargs):
            return FakeResponse()

    def fake_client(**kwargs):
        calls.append(kwargs)
        return FakeClient()

    monkeypatch.setattr(httpx, "AsyncClient", fake_client)
    await NerkhAraProvider().fetch_rows()

    assert calls[0]["trust_env"] is False
