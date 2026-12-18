from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from apps.api.endpoints import funds, funds_v2
from services import fund_read_through


class PriceOnly(SimpleNamespace):
    def __getattr__(self, name):
        return None


@pytest.mark.parametrize("serializer", [funds._ime_fund_to_dict, funds._snapshot_to_dict])
def test_traded_price_cannot_be_serialized_as_nav(serializer):
    row = PriceOnly(symbol="FUND", name="Test fund", price_last=11_000, price_close=10_500)
    result = serializer(row)
    assert (result["price_last"], result["price_close"]) == (11_000, 10_500)
    assert result["nav"] is None and result["nav_source"] is None
    assert result["nav_change_pct"] is None


@pytest.mark.asyncio
async def test_batch_keeps_real_nav_and_never_queries_market_close(monkeypatch):
    monkeypatch.setattr(funds, "fund_nav_symbols", AsyncMock(return_value={"FUND"}))
    db_rows = SimpleNamespace(all=lambda: [
        ("FUND", "1405-09-18", 707_243, 704_035),
        ("FUND", "1405-09-17", 0, -1),
        ("FUND", "1405-09-16", float("nan"), 700_005),
    ])
    session = SimpleNamespace(execute=AsyncMock(return_value=db_rows))
    result = await funds.get_funds_nav_history("EQUITY,FUND", 5, session)
    assert result["nav_status"] == {"FUND": "available", "EQUITY": "not_applicable"}
    assert [p["nav"] for p in result["symbols"]["FUND"]] == [700_005, 707_243]
    assert session.execute.await_count == 1
    assert "brsapi_nav_records" in str(session.execute.await_args.args[0])


@pytest.mark.asyncio
async def test_non_fund_has_no_nav_reads_or_readthrough(monkeypatch):
    for module in (funds, funds_v2, fund_read_through):
        monkeypatch.setattr(module, "fund_nav_symbol", AsyncMock(return_value=False))
    session = SimpleNamespace(execute=AsyncMock())
    assert (await funds.get_fund_nav("EQUITY", session))["status"] == "not_applicable"
    assert (await funds.get_fund_nav_split("EQUITY", session))["status"] == "not_applicable"
    assert await funds_v2._load_nav_points(session, "tse:EQUITY") == []
    service = object.__new__(fund_read_through.FundReadThroughService)
    service.session = session
    service.adapter = SimpleNamespace(fetch_nav=AsyncMock())
    result = await service.get_fund_nav_history("tse:EQUITY")
    assert result.data == [] and result.fetched_from == "not_applicable"
    session.execute.assert_not_awaited()
    service.adapter.fetch_nav.assert_not_awaited()
