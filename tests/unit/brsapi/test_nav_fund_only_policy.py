"""Fund identity and real NAV values are required before NAV leaves a source."""
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from brsapi.config import BrsApiEndpoints
from brsapi.nav_policy import (
    fund_nav_symbols,
    stored_fund_nav_symbols,
    valid_nav_observation_sql,
)
from brsapi.parsers.errors import BrsApiParseError
from brsapi.parsers.tsetmc import TsetmcParser
from brsapi.services.sync_service import BrsApiSyncService

AYAR = "\u0639\u06cc\u0627\u0631"
STOCKS = ("\u0634\u0628\u0631\u06cc\u0632", "\u0648\u0628\u0645\u0644\u062a", "\u0641\u0645\u0644\u06cc", "\u0641\u0632\u0631")


@pytest_asyncio.fixture
async def catalog():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.execute(text(
            "CREATE TABLE instrument_master (id TEXT, l18 TEXT, cs TEXT, cs_sub TEXT, m_board TEXT, state TEXT)"
        ))
        await conn.execute(text("CREATE TABLE funds (symbol TEXT, instrument_id TEXT)"))
        await conn.execute(text(
            "CREATE TABLE brsapi_nav_records (symbol TEXT, nav_issue REAL, nav_redemption REAL)"
        ))
        await conn.execute(
            text("INSERT INTO instrument_master VALUES (:id,:sym,:sector,NULL,NULL,'مجاز')"),
            [{"id": "34144395039913458", "sym": AYAR, "sector": "financial services"}]
            + [{"id": str(i), "sym": sym, "sector": "listed shares"} for i, sym in enumerate(STOCKS)]
            + [{"id": "t1", "sym": "Twin", "sector": "fund"},
               {"id": "t2", "sym": "Twin", "sector": "stock"},
               {"id": "n1", "sym": "NEW-ETF", "sector": "ETF"},
               {"id": "p1", "sym": "Pension", "sector": "\u0635\u0646\u062f\u0648\u0642 \u0628\u0627\u0632\u0646\u0634\u0633\u062a\u06af\u06cc"},
               {"id": "v1", "sym": "VENTURE", "sector": "صندوق سرمایه گذاری قابل معامله"},
               {"id": "h1", "sym": "HALTED", "sector": "صندوق سرمایه گذاری قابل معامله"},
               {"id": "s1", "sym": "SUPPORTED", "sector": "صندوق سرمایه گذاری قابل معامله"}],
        )
        await conn.execute(text(
            "UPDATE instrument_master SET cs_sub=:sub, state=:state WHERE l18=:sym"
        ), [
            {"sym": "VENTURE", "sub": "صندوق سرمایه گذاری جسورانه", "state": "مجاز"},
            {"sym": "HALTED", "sub": "صندوق سرمایه گذاری در سهام", "state": "ممنوع-متوقف"},
            {"sym": "SUPPORTED", "sub": "صندوق سرمایه گذاری در سهام", "state": "مجاز"},
        ])
        await conn.execute(
            text("INSERT INTO funds VALUES (:symbol,:id)"),
            [{"symbol": AYAR, "id": "34144395039913458"}, {"symbol": "Twin", "id": "t1"},
             {"symbol": "VENTURE", "id": "v1"}, {"symbol": "HALTED", "id": "h1"},
             {"symbol": "SUPPORTED", "id": "s1"}],
        )
        await conn.execute(
            text("INSERT INTO brsapi_nav_records VALUES (:symbol,:issue,:redemption)"),
            [{"symbol": AYAR, "issue": 707243, "redemption": 704035},
             {"symbol": AYAR, "issue": None, "redemption": None},
             {"symbol": AYAR, "issue": 0, "redemption": 704035},
             {"symbol": STOCKS[0], "issue": 400, "redemption": 400}],
        )
    try:
        async with AsyncSession(engine) as session:
            yield session
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_exact_catalog_identity_only(catalog):
    assert await fund_nav_symbols(catalog, [AYAR, *STOCKS, "Twin", "UNKNOWN", "Pension", "NEW-ETF"]) == {
        AYAR, "NEW-ETF"
    }


@pytest.mark.asyncio
async def test_nav_provider_capability_excludes_unsupported_fund_classes_and_halted(catalog):
    """Nav.php must not be called for unsupported fund classes or halted funds."""
    assert await fund_nav_symbols(catalog, ["VENTURE", "HALTED", "SUPPORTED"]) == {"SUPPORTED"}


@pytest.mark.asyncio
async def test_historical_stocks_and_placeholder_fund_rows_do_not_become_real_nav(catalog):
    from sqlalchemy import select

    from brsapi.models.tsetmc import NavRecordModel

    fund_symbols = await stored_fund_nav_symbols(catalog)
    rows = await catalog.execute(select(NavRecordModel.symbol, NavRecordModel.nav_issue).where(
        NavRecordModel.symbol.in_(fund_symbols),
        valid_nav_observation_sql(NavRecordModel.nav_issue, NavRecordModel.nav_redemption),
    ))
    assert rows.all() == [(AYAR, 707243.0)]


@pytest.mark.asyncio
async def test_provider_rejects_all_four_equities_and_unknowns_before_any_quota(monkeypatch, catalog):
    from brsapi.client import BrsApiClient, BrsApiResponse, brsapi_settings
    from core.result import Result

    monkeypatch.setattr(brsapi_settings, "enabled", True)
    spy = AsyncMock()
    client = BrsApiClient(api_key="fixture", budget_governor=spy)
    client._client = object()
    fetch = AsyncMock(return_value=Result.ok(BrsApiResponse(
        endpoint=BrsApiEndpoints.NAV.path, status_code=200, data={"fixture": True},
    )))
    monkeypatch.setattr(client, "_do_fetch", fetch)
    for symbol in (*STOCKS, "", "UNKNOWN"):
        result = await client.fetch(BrsApiEndpoints.NAV, params={"l18": symbol}, nav_session=catalog)
        assert result.error_code == "nav_not_applicable"
    spy.check_allowed.assert_not_awaited()
    fetch.assert_not_awaited()
    result = await client.fetch(BrsApiEndpoints.NAV, params={"l18": AYAR}, nav_session=catalog)
    assert result.success
    fetch.assert_awaited_once()


@pytest.mark.asyncio
async def test_sync_and_live_download_classify_equities_without_spend(monkeypatch, catalog):
    from apps.api.endpoints import brsapi

    fake_client = AsyncMock()
    monkeypatch.setattr(brsapi, "get_client", fake_client)
    svc = BrsApiSyncService(client=fake_client)
    report = await svc.sync_nav(catalog, STOCKS[0])
    assert report.outcome == "not_applicable"
    batch = await svc.sync_nav_all(catalog, symbols=list(STOCKS), sleep_seconds=0)
    assert set(batch.not_applicable_symbols) == set(STOCKS)
    assert batch.no_data_symbols == []
    with pytest.raises(HTTPException) as error:
        await brsapi.download_section(
            "nav", format="json", live=True, limit=10,
            date_start=None, date_end=None, symbol=STOCKS[0], session=catalog,
        )
    assert error.value.status_code == 422
    assert error.value.detail["code"] == "nav_not_applicable"
    fake_client.assert_not_awaited()
    fake_client.fetch.assert_not_awaited()


def test_valid_nav_keeps_real_values_not_statistical_nav():
    value = TsetmcParser.parse_nav({
        "l18": AYAR, "date": "1405/09/18", "time": "14:52:09",
        "psubtran": "707,243", "predtran": 704035,
    })
    assert value["date"] == "1405-09-18"
    assert value["time"] == "14:52:09"
    assert value["nav_issue"] == 707243 and value["nav_redemption"] == 704035
    assert "nav_statistical" not in value
    assert TsetmcParser.parse_nav({"l18": AYAR, "date": "1405-09-18"}) is None
    assert TsetmcParser.parse_nav({"psubtran": None, "predtran": ""}) is None


@pytest.mark.parametrize("raw", [
    {"psubtran": 0}, {"psubtran": -1}, {"psubtran": "inf"}, {"psubtran": "NaN"},
    {"psubtran": "none"}, {"psubtran": True}, {"psubtran": 500_000_001},
    {"psubtran": 707243, "date": "1405-00-10"},
    {"psubtran": 707243, "time": "24:00:00"},
])
def test_invalid_observation_cannot_be_persisted(raw):
    with pytest.raises(BrsApiParseError):
        TsetmcParser.parse_nav({"date": "1405-09-18", **raw})


@pytest.mark.asyncio
async def test_alert_reader_never_reads_stock_nav_even_if_in_legacy_table(monkeypatch, catalog):
    from services.alert_engine import data

    read_rows = AsyncMock(return_value=[{
        "nav_issue": 707243, "nav_redemption": 704035, "date": "1405-09-18",
        "time": "14:52:09", "fetched_at": "2026-12-09 11:22:09",
    }])
    monkeypatch.setattr(data, "_rows_by_symbol", read_rows)
    assert await data.load_official_nav(catalog, STOCKS[0]) is None
    read_rows.assert_not_awaited()
    result = await data.load_official_nav(catalog, AYAR)
    assert result["nav_redemption"] == 704035
    sql = read_rows.await_args.args[1]
    assert "nav_redemption > 0" in sql and "nav_issue > 0" in sql
