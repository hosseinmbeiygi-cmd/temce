from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from apps.api.endpoints import screener, screener110, screener_v2
from services import smart_screener_v2


def _row(symbol, signal, score):
    return smart_screener_v2.EnhancedScreenedSymbol(
        symbol=symbol, name=symbol, market="BOURS", industry="test",
        last_price=0, change_pct=float("inf"), volume=100, value=1000,
        composite_signal=signal, composite_score=score,
        rsi=float("nan"), market_value=float("inf"),
    )


@pytest.fixture
def v2_market(monkeypatch):
    rows = [_row("SELL", "sell", 0.9), _row("BUY_1", "buy", 0.8), _row("BUY_2", "buy", 0.7)]
    data = AsyncMock(return_value=([{"symbol": row.symbol} for row in rows], [], {}))
    monkeypatch.setattr(screener_v2, "_fetch_v2_market_data", data)
    monkeypatch.setattr(screener_v2, "_check_rate_limit", lambda _ip: True)
    monkeypatch.setattr(screener_v2, "_CACHE", {})
    configs = []

    def fake_batch(self, **kw):
        configs.append(self.config)
        return rows[:kw["limit"]], self._compute_stats(rows, rows)

    monkeypatch.setattr(smart_screener_v2.SmartScreenerV2, "batch_analyze", fake_batch)
    return data, configs


def _v2_http():
    app = FastAPI()
    app.include_router(screener_v2.router, prefix="/screener-v2")
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_v2_get_paginates_same_sample_and_serializes_nonfinite_as_null(v2_market):
    data, _ = v2_market
    async with _v2_http() as client:
        second = (await client.get("/screener-v2", params={"page": 2, "page_size": 1})).json()["data"]
        first = (await client.get("/screener-v2", params={"page_size": 2})).json()["data"]

    assert [row["symbol"] for row in second["items"]] == ["BUY_1"]
    assert [row["symbol"] for row in first["items"]] == ["SELL", "BUY_1"]
    assert second["total"] == first["total"] == 3
    assert second["total_pages"] == 3
    assert first["universe"] == {"scope": "bounded_snapshot_sample", "scanned": 3, "limit": 200}
    item = second["items"][0]
    assert item["last_price"] == 0
    assert item["rsi"] is item["market_value_toman"] is item["change_pct"] is None
    assert all(call.kwargs == {"limit": 200} for call in data.await_args_list)


@pytest.mark.asyncio
async def test_v2_signal_matches_past_page_limit_and_does_not_cross_cache_options(v2_market):
    data, configs = v2_market
    async with _v2_http() as client:
        base = {"limit": 1}
        first = (await client.post("/screener-v2/filter", json={**base, "signal_filter": "buy"})).json()["data"]
        second = (await client.post("/screener-v2/filter", json={**base, "signal_filter": "sell"})).json()["data"]
        third = (await client.post("/screener-v2/filter", json={
            **base, "signal_filter": "buy", "timeframe": "weekly", "risk_tolerance": "low", "include_details": False,
        })).json()["data"]
        fourth = (await client.post("/screener-v2/filter", json={
            **base, "signal_filter": "buy", "page": 2,
        })).json()["data"]
        cached = (await client.post("/screener-v2/filter", json={**base, "signal_filter": "buy"})).json()["data"]

    assert first["items"][0]["symbol"] == "BUY_1"
    assert first["total"] == first["stats"]["total"] == 2
    assert first["stats"]["signal_distribution"] == {"buy": 2}
    assert second["items"][0]["symbol"] == "SELL"
    assert third["items"][0]["symbol"] == "BUY_1"
    assert "support_level" not in third["items"][0]
    assert fourth["items"][0]["symbol"] == "BUY_2"
    assert cached == first
    assert data.await_count == 4
    assert configs[2].timeframe == "weekly"
    assert configs[2].risk_multiplier != configs[0].risk_multiplier


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"filters": [{"field": "rsi", "operator": "gte", "value": "NaN"}]},
    {"filters": [{"field": "rsi", "operator": "between", "value": 20}]},
    {"filters": [{"field": "rsi", "operator": "between", "value": 40, "value_to": 30}]},
    {"filters": [{"field": "rsi"}]},
    {"filters": [{"field": "__class__", "value": "x"}]},
    {"signal_filter": "unknown"},
    {"timeframe": "hourly"},
])
async def test_v2_rejects_bad_filter_before_loading_market(v2_market, body):
    data, _ = v2_market
    async with _v2_http() as client:
        response = await client.post("/screener-v2/filter", json=body)
    assert response.status_code == 422
    data.assert_not_awaited()


@pytest.mark.asyncio
async def test_basic_filter_returns_total_matches_and_available_quote_fields(monkeypatch):
    from types import SimpleNamespace

    from services import screener_service

    monkeypatch.setattr(screener, "_CACHE", {})
    monkeypatch.setattr(screener, "_check_rate_limit", lambda _: True)
    get_market = AsyncMock(return_value=([{"symbol": "TEST"}], []))
    monkeypatch.setattr(screener, "_fetch_screen_data_with_session", get_market)
    item = SimpleNamespace(
        symbol="TEST", name="Test", market="BOURS", industry="test", last_price=85,
        change_pct=2, volume=100, value=8500, smc_score=0.2, phase="neutral", rank=1,
        reason="", liquidity_score=0.5, power_score=0.4, structure_score=0.5,
        orderflow_score=0.3, trigger_score=0.2,
        details={"price_first": 83, "price_min": 81, "price_max": 86, "price_yesterday": 82},
    )
    async def fake_screen(self, **kw):
        return [item], {"total": 3}

    monkeypatch.setattr(screener_service.ScreenerService, "screen_with_filters", fake_screen)
    result = await screener.screener_filter(screener.ScreenerFilterRequest(limit=1), session=object())
    assert result.success
    assert result.data.total == 3
    assert result.data.universe == {"scope": "bounded_snapshot_sample", "scanned": 1, "limit": 200}
    assert result.data.items[0].price_max == 86
    assert result.data.items[0].price_first == 83
    assert get_market.await_args.kwargs == {"limit": 200}


@pytest.mark.asyncio
async def test_top_buys_never_resurrect_stale_names_from_previous_cycles():
    from sqlalchemy import create_engine

    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            """CREATE TABLE screener_signals (
                symbol TEXT, decision TEXT, generated_at TEXT, final_score REAL, adjusted_score REAL, live_pe REAL,
                current_price REAL, stop_loss_price REAL, institutional_ratio REAL, volume_spike REAL,
                risk_ok BOOLEAN, negative_filters_count INT, score_fundamental REAL, score_valuation REAL,
                score_institutional REAL, score_technical REAL
            )"""
        )
        conn.exec_driver_sql("INSERT INTO screener_signals(symbol,decision,generated_at,final_score) VALUES (?,?,?,?)", [
            ("STALE", "\u062e\u0631\u06cc\u062f", "2026-01-02", 99),
            ("CURRENT", "\u062e\u0631\u06cc\u062f", "2026-01-03", 79),
            ("NEUTRAL", "hold", "2026-01-03", 81),
        ])
        class InMemorySession:
            async def execute(self, query, params):
                return conn.execute(query, params)

        response = await screener110.screener110_top_buys(limit=10, session=InMemorySession())
        assert response.success
        assert response.data["cycle_generated_at"] == "2026-01-03"
        assert [row["symbol"] for row in response.data["items"]] == ["CURRENT"]

        conn.exec_driver_sql(
            "INSERT INTO screener_signals(symbol,decision,generated_at,final_score) VALUES (?,?,?,?)",
            ("NEUTRAL", "hold", "2026-01-04", 81),
        )
        empty = await screener110.screener110_top_buys(limit=10, session=InMemorySession())
        assert empty.success
        assert empty.data["cycle_generated_at"] == "2026-01-04"
        assert empty.data["items"] == []


@pytest.mark.asyncio
async def test_compare_discloses_missing_names_and_does_not_mix_alias_history(monkeypatch):
    from brsapi.services import query_service
    from core import database
    from services import market_watch_helper

    async def fake_session():
        yield object()

    monkeypatch.setattr(database, "get_session", fake_session)
    monkeypatch.setattr(screener_v2, "_check_rate_limit", lambda _: True)
    snapshots = [{"symbol": "FOUND", "ins_id": "123", "fetched_at": "2026-01-03T08:30:00Z"}]
    monkeypatch.setattr(query_service.BrsApiQueryService, "get_enriched_snapshots", AsyncMock(return_value=snapshots))
    history = [{"ins_id": "123", "date": "2026-01-02"}, {"ins_id": "456", "date": "2026-01-01"}]
    loader = AsyncMock(return_value=history)
    monkeypatch.setattr(query_service.BrsApiQueryService, "get_historical_daily", loader)

    def convert(raw):
        assert raw == [history[0]]
        return []

    monkeypatch.setattr(market_watch_helper, "candles_from_daily_rows", convert)
    monkeypatch.setattr(smart_screener_v2.SmartScreenerV2, "analyze_symbol", lambda *_: _row("FOUND", "buy", 0.1))
    async with _v2_http() as client:
        response = await client.get("/screener-v2/compare", params={"symbols": "FOUND,ABSENT"})
    result = response.json()["data"]
    loader.assert_awaited_once()
    assert loader.await_args.kwargs["ins_id"] == "123"
    assert result["unavailable_symbols"] == ["ABSENT"]
    assert result["items"][0]["ins_code"] == "123"
    assert result["items"][0]["snapshot_fetched_at"] == "2026-01-03T08:30:00Z"


@pytest.mark.asyncio
async def test_sector_stats_do_not_conflate_missing_nan_or_legitimate_zero(monkeypatch):
    from brsapi.services import query_service
    from core import database

    async def fake_session():
        yield object()

    monkeypatch.setattr(database, "get_session", fake_session)
    monkeypatch.setattr(screener_v2, "_check_rate_limit", lambda _: True)
    monkeypatch.setattr(screener_v2, "_CACHE", {})
    snapshots = [
        {"sector": "measured", "price_last_change_pct": 4, "trade_volume": 0},
        {"sector": "measured", "price_last_change_pct": 0, "market_value": 15},
        {"sector": "measured", "price_last_change_pct": "NaN"},
        {"sector": "unmeasured", "trade_volume": None},
    ]
    monkeypatch.setattr(query_service.BrsApiQueryService, "get_enriched_snapshots", AsyncMock(return_value=snapshots))
    async with _v2_http() as client:
        response = await client.get("/screener-v2/sectors")
    sectors = response.json()["data"]["sectors"]
    measured, unmeasured = sectors
    assert measured["symbol_count"] == 3
    assert measured["change_measured_count"] == 2
    assert measured["avg_change_pct"] == 2
    assert measured["breadth"] == 0.5
    assert measured["total_volume"] == 0
    assert measured["volume_measured_count"] == 1
    assert unmeasured["avg_change_pct"] is unmeasured["breadth"] is unmeasured["total_volume"] is None
    assert unmeasured["signal"] == "not_measured"
