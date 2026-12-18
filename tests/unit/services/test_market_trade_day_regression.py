from datetime import date
from unittest.mock import AsyncMock

import pytest
from services.market_service import MarketService


@pytest.mark.asyncio
async def test_true_jalali_trade_date_not_old_gregorian_fetch_date():
    class Reader:
        get_historical_daily_range = AsyncMock(return_value=[
            {"date":"1405/09/15","gregorian_date":"2026-12-07","price_last":20170,"trade_volume":2158428},
            {"date":"1405-09-16","gregorian_date":"2026-12-07","price_last":20500,"trade_volume":13599402},
        ])
    db = Reader()
    service = MarketService(brsapi_query_service=db)
    result = await service.get_ohlcv("SIDCO", "2026-12-06", "2026-12-06")
    assert result.success
    assert [(r["date"],r["close"]) for r in result.value] == [("2026-12-06",20170)]
    db.get_historical_daily_range.assert_awaited_once_with("SIDCO", date(2026,12,6), date(2026,12,6), limit=500)


def test_same_day_different_official_ids_or_price_are_not_combined():
    service = MarketService
    rows = [{"date":"1405/09/15","price_last":1,"ins_id":"37281199178613855"},
            {"date":"2026-12-06","price_last":1,"ins_id":"37281199178613856"},
            {"date":"2026-12-07","price_last":3,"ins_id":"37281199178613855"}]
    out = service._normalize_history(rows,date(2026,12,6),date(2026,12,7))
    assert [i["date"] for i in out] == ["2026-12-07"]

