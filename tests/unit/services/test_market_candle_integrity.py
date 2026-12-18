"""Typed chart candles must not mislabel another series as the requested one."""

from datetime import date
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from apps.api.dependencies import get_market_service
from apps.api.endpoints.market import router
from core.result import Result
from services.market_service import MarketService


def _candle(kind: str, price: float, **overrides: object) -> dict:
    bar = {
        "candle_type": kind,
        "gregorian_date": "2026-12-06",
        "time": "09:02:00" if kind == "1" else None,
        "open": price,
        "high": price + 10.0,
        "low": price - 10.0,
        "close": price,
        "volume": 500.0,
    }
    return {**bar, **overrides}


@pytest.fixture
def chart():
    provider = AsyncMock()
    provider.get_candlesticks.return_value = []
    service = MarketService(
        quote_repo=object(), instrument_repo=object(), brsapi_query_service=provider
    )
    raw = {
        "date": date(2026, 12, 6).isoformat(),
        "open": 1000.0,
        "high": 1010.0,
        "low": 990.0,
        "close": 1000.0,
        "volume": 500.0,
    }
    service.get_ohlcv = AsyncMock(return_value=Result.ok([raw]))
    app = FastAPI()
    app.include_router(router, prefix="/market")
    app.dependency_overrides[get_market_service] = lambda: service
    return app, service, provider, raw


async def _get(app: FastAPI, kind: str) -> dict:
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://fixture") as client:
        response = await client.get("/market/candles/AAA", params={"type": kind, "limit": 2})
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("kind", ["1", "3"])
async def test_missing_typed_series_is_an_explicit_empty_result(chart, kind: str):
    app, service, provider, _ = chart
    result = await _get(app, kind)
    assert result["success"] is True
    assert result["data"] == []
    provider.get_candlesticks.assert_awaited_once_with("AAA", candle_type=kind, limit=2)
    service.get_ohlcv.assert_not_awaited()


@pytest.mark.parametrize(
    ("kind", "row"),
    [
        ("1", _candle("1", 600.0, time=None)),
        ("1", _candle("1", 600.0, time="25:15:00")),
        ("3", _candle("3", 600.0, close=float("nan"))),
        ("3", _candle("3", 600.0, low=900.0)),
        ("3", _candle("3", 600.0, gregorian_date="not-a-date")),
        ("3", _candle("2", 1000.0)),
    ],
)
async def test_invalid_typed_bars_fail_without_generic_fallback(chart, kind: str, row: dict):
    app, service, provider, _ = chart
    provider.get_candlesticks.return_value = [row]
    result = await _get(app, kind)
    assert result["success"] is False
    assert result["data"] == []
    assert result["error"]
    service.get_ohlcv.assert_not_awaited()


@pytest.mark.parametrize("kind", ["1", "3"])
async def test_typed_source_error_is_not_reported_as_missing_data(chart, kind: str):
    app, service, provider, _ = chart
    provider.get_candlesticks.side_effect = RuntimeError("stub outage")
    result = await _get(app, kind)
    assert result["success"] is False
    assert result["data"] == []
    service.get_ohlcv.assert_not_awaited()


async def test_raw_daily_lookup_may_fall_back_to_raw_history(chart):
    app, service, provider, raw = chart
    result = await _get(app, "2")
    assert result["success"] is True
    assert result["data"] == [raw]
    provider.get_candlesticks.assert_awaited_once_with("AAA", candle_type="2", limit=2)
    service.get_ohlcv.assert_awaited_once()


async def test_adjusted_bars_remain_distinct_and_oldest_first(chart):
    app, service, provider, _ = chart
    provider.get_candlesticks.return_value = [
        _candle("3", 700.0, gregorian_date="2026-12-07"),
        _candle("3", 600.0),
    ]
    result = await _get(app, "3")
    assert result["success"] is True
    assert [row["date"] for row in result["data"]] == ["2026-12-06", "2026-12-07"]
    assert [row["close"] for row in result["data"]] == [600.0, 700.0]
    service.get_ohlcv.assert_not_awaited()


async def test_valid_intraday_retains_time(chart):
    app, service, provider, _ = chart
    provider.get_candlesticks.return_value = [_candle("1", 625.0)]
    result = await _get(app, "1")
    assert result["success"] is True
    assert result["data"][0]["time"] == "09:02:00"
    assert result["data"][0]["close"] == 625.0
    service.get_ohlcv.assert_not_awaited()

