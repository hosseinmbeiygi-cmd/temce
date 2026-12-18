"""Focus provider tests use only fixture payloads and HTTP mock transport."""

from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest

from services import focus_official_provider as focus

ID = "37281199178613855"
SYMBOL = "\u0633\u06cc\u062f\u06a9\u0648"
D6 = date(2026, 12, 6)
D7 = date(2026, 12, 7)
NOW = datetime(2026, 12, 7, 9, 2, tzinfo=UTC)


def row(**updates):
    return dict(
        {
            "insCode": int(ID),
            "dEven": 20261206,
            "hEven": 123000,
            "priceFirst": 20650,
            "priceMin": 19910,
            "priceMax": 20650,
            "pClosing": 20100,
            "pDrCotVal": 20170,
            "priceYesterday": 20200,
            "zTotTran": 363,
            "qTotTran5J": 2158428,
            "qTotCap": 43391319840,
        },
        **updates,
    )


@pytest.mark.asyncio
async def test_official_daily_preserves_id_and_excludes_live_bar():
    paths = []

    async def fake(path):
        paths.append(path)
        return {"closingPriceDaily": [row(dEven=20261207), row()]}

    provider = focus.FocusOfficialProvider(transport=fake)
    result = await provider.daily(ID, SYMBOL, D6, D6, D6)
    assert result.provider == "tsetmc" and result.latest_session == D6
    assert paths == [f"/ClosingPrice/GetClosingPriceDailyList/{ID}/60"]
    values = result.bars[0].history_values()
    assert len(result.bars) == 1
    assert values["ins_id"] == values["instrument_id"] == ID
    assert values["date"] == "1405-09-15" and values["gregorian_date"] == D6
    assert values["price_last"] == 20170 and values["price_close"] == 20100
    assert values["trade_volume"] == 2158428 and values["trade_count"] == 363


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"insCode": 37281199178613860}, "provider_identity_mismatch"),
        ({"l18": "Other"}, "provider_identity_mismatch"),
        ({"pDrCotVal": 1}, "inconsistent_daily_prices"),
        ({"qTotCap": None}, "invalid_numeric_value"),
        ({"zTotTran": False}, "invalid_numeric_value"),
        ({"hEven": 999999}, "invalid_market_time"),
        ({"dEven": 20261232}, "invalid_market_date"),
    ],
)
@pytest.mark.asyncio
async def test_bad_official_payload_is_rejected(changes, code):
    async def fake(path):
        return {"closingPriceDaily": [row(**changes)]}

    with pytest.raises(focus.FocusProviderError, match=f"^{code}$"):
        await focus.FocusOfficialProvider(transport=fake).daily(ID, SYMBOL, D6, D6, D6)


@pytest.mark.asyncio
async def test_stale_official_payload_uses_read_only_backup():
    async def primary(path):
        return {"closingPriceDaily": [row()]}

    async def backup(code, symbol):
        assert (code, symbol) == (ID, SYMBOL)
        return [
            {
                "date": "1405/09/16",
                "time": "12:30:00",
                "tno": "662",
                "tvol": "13599402",
                "tval": 280948448210,
                "pmin": 20150,
                "pmax": 20700,
                "pf": 20150,
                "pl": 20500,
                "pc": 20660,
                "py": 20100,
            }
        ]

    batch = await focus.FocusOfficialProvider(transport=primary).daily(ID, SYMBOL, D6, D7, D7, backup=backup)
    assert batch.provider == "brsapi"
    assert batch.primary_failure == "provider_history_stale"
    assert batch.bars[0].trade_date == D7 and batch.bars[0].price_close == 20660


@pytest.mark.asyncio
async def test_official_429_cooldown_and_retry_header(monkeypatch):
    calls = []

    def answer(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "3600"})

    original = httpx.AsyncClient
    monkeypatch.setattr(
        focus.httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(answer), **kwargs)
    )
    adapter = focus.FocusOfficialProvider()
    with pytest.raises(focus.FocusProviderError, match="official_rate_limited"):
        await adapter.daily(ID, SYMBOL, D6, D6)
    assert adapter._blocked_until - focus.time.monotonic() > 3590
    with pytest.raises(focus.FocusProviderError, match="official_cooldown"):
        await adapter.daily(ID, SYMBOL, D6, D6)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_quote_uses_exchange_timestamp_not_local_fetch_time():
    async def fake(path):
        assert path.endswith("/" + ID)
        return {"closingPriceInfo": row(dEven=20261207)}

    adapter = focus.FocusOfficialProvider(transport=fake)
    item = await adapter.quote(ID, SYMBOL, now=NOW, expected_session=D7, max_age_seconds=120)
    values = item.snapshot_values()
    assert values["fetched_at"] == NOW.replace(minute=0)
    assert values["time"] == "12:30:00" and values["price_last"] == Decimal(20170)
    assert '"temce_provider": "tsetmc"' in values["raw_json"]
    assert "bid_price_1" not in values


@pytest.mark.asyncio
async def test_stale_quote_cannot_be_relabelled_as_fresh():
    async def fake(path):
        return row(dEven=20261207, hEven=120001)

    adapter = focus.FocusOfficialProvider(transport=fake)
    with pytest.raises(focus.FocusProviderError, match="quote_stale_or_future"):
        await adapter.quote(ID, SYMBOL, now=NOW, expected_session=D7, max_age_seconds=120)


@pytest.mark.asyncio
async def test_rejects_ambiguous_duplicate_dates():
    async def fake(path):
        return {"closingPriceDaily": [row(), row(pClosing=20110)]}

    with pytest.raises(focus.FocusProviderError, match="duplicate_daily_session"):
        await focus.FocusOfficialProvider(transport=fake).daily(ID, SYMBOL, D6, D6, D6)


@pytest.mark.asyncio
async def test_closed_market_with_no_trades_does_not_invent_bar():
    async def fake(path):
        return {"closingPriceDaily": [row(zTotTran=0, qTotTran5J=0, qTotCap=0)]}

    with pytest.raises(focus.FocusProviderError, match="no_verified_traded_sessions"):
        await focus.FocusOfficialProvider(transport=fake).daily(ID, SYMBOL, D6, D6, D6)
