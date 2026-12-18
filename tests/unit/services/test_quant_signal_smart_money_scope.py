from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.result import Result
from services.quant_signal_orchestrator import QuantSignalOrchestrator
from services.smart_money_service import SmartMoneyService


class _SessionContext:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


@pytest.mark.asyncio
async def test_smart_money_is_stock_scoped_and_market_keyed(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    batch_calls: list[list[str]] = []

    class FakeService:
        def __init__(self, session=None):
            self.session = session

        async def analyze_many(self, symbols: list[str]):
            batch_calls.append(symbols)
            calls.extend(symbols)
            return {symbol: Result.ok({"smart_money_score": 0.8, "meta": {}}) for symbol in symbols}

    monkeypatch.setattr(
        "core.database.async_session_factory",
        lambda: _SessionContext(),
    )
    monkeypatch.setattr(
        "services.smart_money_service.SmartMoneyService",
        FakeService,
    )

    result = await QuantSignalOrchestrator()._fetch_smart_money_analyses([
        SimpleNamespace(symbol="فولاد", market="stock"),
        SimpleNamespace(symbol="فولاد", market="stock"),
        SimpleNamespace(symbol="فولاد", market="gold"),
        SimpleNamespace(symbol="BTC", market="crypto"),
    ])

    assert calls == ["فولاد"]
    assert batch_calls == [["فولاد"]]
    assert set(result) == {"فولاد_stock"}


class _BatchResult:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class _BatchSession:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    async def execute(self, statement, params):
        self.calls.append((str(statement), params))
        return next(self.responses)


@pytest.mark.asyncio
async def test_smart_money_analyze_many_uses_three_batch_queries(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _BatchSession([
        _BatchResult([{
            "symbol": "فولاد", "price_close": 100, "price_first": 99,
            "price_max": 101, "price_min": 98, "price_last": 100,
            "trade_volume": 1000, "trade_value": 100000, "trade_count": 10,
            "buy_real_volume": 600, "buy_legal_volume": 400,
            "sell_real_volume": 500, "sell_legal_volume": 500,
            "buy_real_count": 10, "buy_legal_count": 2,
            "sell_real_count": 8, "sell_legal_count": 2,
            "price_last_change": 1, "price_last_change_pct": 1,
            "date": "1404-09-12", "time": "12:30:00",
        }]),
        _BatchResult([{
            "symbol": "فولاد", "date": "1404-09-11", "price_close": 99,
            "price_first": 98, "price_max": 100, "price_min": 97,
            "price_last": 99, "trade_volume": 900, "trade_value": 89100,
            "trade_count": 9,
        }]),
        _BatchResult([{
            "symbol": "فولاد", "date": "1404-09-11", "buy_real_volume": 500,
            "sell_real_volume": 400, "buy_real_count": 9, "sell_real_count": 8,
            "buy_legal_volume": 400, "sell_legal_volume": 500,
            "buy_legal_count": 1, "sell_legal_count": 1,
        }]),
    ])

    service = SmartMoneyService(session=session)
    result = await service.analyze_many(["فولاد", "فولاد", "غیرموجود"])

    assert set(result) == {"فولاد", "غیرموجود"}
    assert result["فولاد"].success is True
    assert result["غیرموجود"].success is False
    assert len(session.calls) == 3
    assert "mv_latest_brsapi_symbol_snapshot" in session.calls[0][0]
    assert "IN" in session.calls[0][0]
    assert all("LATERAL" in sql for sql, _ in session.calls[1:])
    assert all("ROW_NUMBER" not in sql for sql, _ in session.calls[1:])


@pytest.mark.asyncio
async def test_confidence_market_condition_uses_latest_snapshot_view_and_caches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import services.confidence_scorer as confidence_module

    class _Result:
        def fetchone(self):
            return (0.6, 0.02)

    class _Session:
        def __init__(self):
            self.calls = []

        async def execute(self, statement):
            self.calls.append(str(statement))
            return _Result()

    class _Factory:
        def __init__(self, session):
            self.session = session

        def __call__(self):
            return _SessionContextFor(self.session)

    class _SessionContextFor:
        def __init__(self, session):
            self.session = session

        async def __aenter__(self):
            return self.session

        async def __aexit__(self, *_args):
            return False

    session = _Session()
    confidence_module._market_condition_ttl_cache.clear()
    monkeypatch.setattr("core.database.async_session_factory", _Factory(session))

    scorer = confidence_module.ConfidenceScorer()
    first = await scorer._get_market_condition("stock")
    second = await scorer._get_market_condition("stock")

    assert first == second
    assert len(session.calls) == 1
    assert "mv_latest_brsapi_symbol_snapshot" in session.calls[0]

    for market, table in {
        "crypto": "brsapi_crypto_prices",
        "option": "brsapi_option_snapshots",
        "commodity": "brsapi_commodity_prices",
        "ime": "brsapi_ime_futures",
    }.items():
        await scorer._get_market_condition(market)
        assert table in session.calls[-1]
        if market in {"crypto", "option"}:
            assert "ORDER BY id DESC" in session.calls[-1]
            assert "LIMIT 5000" in session.calls[-1]
        else:
            assert "MAX(fetched_at)" in session.calls[-1]
