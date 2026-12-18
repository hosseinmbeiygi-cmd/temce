"""Deterministic regressions for screener rankings and input provenance."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from services.screener_service import ScreenerPipeline, ScreenerService, build_real_history_from_rows
from services.smart_screener_v2 import EnhancedScreenedSymbol, SmartScreenerV2


def _watch(symbol, price, **fields):
    return {"symbol": symbol, "price_close": price, "price_last": price, "trade_volume": 100, **fields}


@pytest.mark.asyncio
async def test_live_quote_changes_and_prior_response_rank_never_leak_from_cache():
    service = ScreenerService()
    service._fetch_real_history = AsyncMock(return_value=[])
    instruments = [{"symbol": "TEST", "name": "first"}]
    first, _ = await service.screen(instruments, [_watch("TEST", 100)])
    first[0].details["private_mutation"] = True
    first[0].rank = 99
    same_quote, _ = await service.screen([{"symbol": "TEST", "name": "new name"}], [_watch("TEST", 100)])
    assert same_quote[0].name == "new name"
    assert same_quote[0].rank == 1
    assert "private_mutation" not in same_quote[0].details

    updated, _ = await service.screen(instruments, [_watch("TEST", 125)])
    assert updated[0].last_price == 125
    service._fetch_real_history.assert_awaited_once_with("TEST")


@pytest.mark.asyncio
async def test_history_is_pinned_to_exchange_id_without_conflating_market_and_fetch_time():
    db = MagicMock()
    daily = MagicMock()
    daily.fetchall.return_value = [SimpleNamespace(_mapping={"date": "2026-03-01", "price_close": 90})]
    flow = MagicMock()
    flow.fetchall.return_value = []
    db.execute = AsyncMock(side_effect=[daily, flow, daily, flow])
    service = ScreenerService(session=db)
    for instrument_id in ("old-id", "new-id"):
        results, _ = await service.screen(
            [{"symbol": "REUSED"}],
            [_watch("REUSED", 100, ins_id=instrument_id, time="10:11:12", fetched_at="2026-03-01T10:12:00Z")],
        )
        assert results[0].details["provider_quote_time"] == "10:11:12"
        assert results[0].details["snapshot_fetched_at"] == "2026-03-01T10:12:00Z"
    statements = db.execute.await_args_list
    assert [call.args[1]["ins_id"] for call in statements] == ["old-id", "old-id", "new-id", "new-id"]
    assert all("ins_id = :ins_id" in str(call.args[0]) for call in statements)


@pytest.mark.asyncio
@pytest.mark.parametrize("sort_order, expected", [("asc", ["A", "B"]), ("desc", ["B", "A"])])
async def test_fundamental_sort_uses_raw_values_with_missing_last_even_without_details(sort_order, expected):
    service = ScreenerService()
    instruments = [{"symbol": symbol} for symbol in ["C", "B", "A", "BROKEN"]]
    watch = [
        _watch("C", 100, pe_ratio="NaN"), _watch("A", 100, pe_ratio=-2),
        _watch("B", 100, pe_ratio=0), _watch("BROKEN", float("inf"), pe_ratio=-100),
    ]
    results, stats = await service.screen_with_filters(instruments, watch, sort_by="pe_ratio", sort_order=sort_order)
    assert [row.symbol for row in results] == [*expected, "C"]
    assert stats["total"] == 3


@pytest.mark.asyncio
async def test_explicit_codal_filter_cannot_accept_unmeasured_fundamentals():
    service = ScreenerService()
    service._fetch_fundamental_data = AsyncMock(return_value={
        "NAN": {"debt_to_equity": float("nan")}, "ZERO": {"debt_to_equity": 0},
    })
    instruments = [{"symbol": symbol} for symbol in ("MISSING", "NAN", "ZERO")]
    rows, _ = await service.screen(instruments, [_watch(i["symbol"], 100) for i in instruments], max_debt_to_equity=3)
    assert [row.symbol for row in rows] == ["ZERO"]


def test_fingerprint_changes_when_same_length_history_or_real_legal_quote_changes():
    quote = {"price_close": 100, "real_buy_count": 12}
    old_history = [{"price_close": 80}, {"price_close": 95}]
    key = ScreenerPipeline._cache_key("TEST", quote, old_history)
    assert key != ScreenerPipeline._cache_key("TEST", {**quote, "real_buy_count": 13}, old_history)
    assert key != ScreenerPipeline._cache_key("TEST", quote, [{"price_close": 81}, old_history[-1]])
    rows = build_real_history_from_rows([
        {"date": "2026-03-01", "price_close": float("nan")},
        {"date": "2026-03-02", "price_close": 95},
    ])
    assert [row["price_close"] for row in rows] == [95]


def test_v2_cannot_pass_null_filter_in_or_or_mutate_a_stale_row():
    service = SmartScreenerV2()
    bad_or = [{"field": "rsi", "operator": "lte", "value": None}, {"field": "last_price", "operator": "lt", "value": 10}]
    row = EnhancedScreenedSymbol("A", "A", "", "", 100, 0, 100, 10_000)
    assert not service._apply_client_filters(row, bad_or, "or")
    quote = {"symbol": "A", "price_close": 100, "price_high": 102, "price_low": 98, "eps": 0}
    first = service.analyze_symbol("A", "OLD", "", "", quote, [])
    assert first.eps == 0
    first.rank = 99
    assert service.analyze_symbol("A", "NEW", "", "", quote, []).rank == 0
    updated = service.analyze_symbol("A", "NEW", "", "", {**quote, "price_close": 110}, [])
    assert (updated.name, updated.last_price) == ("NEW", 110)
