"""Calendar contract for the actual read-only historical daily endpoint."""

from contextlib import asynccontextmanager
from datetime import date

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import MetaData, create_engine
from sqlalchemy.orm import Session

from apps.api.endpoints.brsapi import get_db_session, router
from brsapi.models.tsetmc import HistoricalDailyModel
from core.time.market_dates import parse_market_date


@asynccontextmanager
async def history_client():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        raw = conn.connection.driver_connection
        raw.create_function(
            "jalali_to_gregorian", 1, lambda v: p.gregorian_date.toordinal() if (p := parse_market_date(v)) else None
        )
        raw.create_function("make_date", 3, lambda y, m, d: date(y, m, d).toordinal())
        raw.create_function("to_char", 2, lambda day, fmt: date.fromordinal(day).isoformat() if day else None)
        fixture_table = HistoricalDailyModel.__table__.to_metadata(MetaData())
        fixture_table.c.id.autoincrement = False
        fixture_table.create(conn)
        conn.execute(
            fixture_table.insert(),
            [
                {"id": 1, "symbol": "SAMPLE", "date": "1405-09-10", "price_close": 10},
                {"id": 2, "symbol": "SAMPLE", "date": "2026-12-02", "price_close": 11},
                {"id": 3, "symbol": "SAMPLE", "date": "1405/09/12", "price_close": 12},
                {"id": 4, "symbol": "SAMPLE", "date": "14050913", "price_close": 13},
                {"id": 5, "symbol": "SAMPLE", "date": "2026-11-31", "price_close": 1},
                {"id": 6, "symbol": "OTHER", "date": "2026-12-03", "price_close": 99},
                {"id": 7, "symbol": "SAMPLE", "date": "1405-09-31", "price_close": 1},
            ],
        )

        class Database:
            async def execute(self, stmt):
                # Persist the ORM context for result materialization. Never use ambient DB.
                return session.execute(stmt)

        with Session(bind=conn) as session:
            app = FastAPI()
            app.include_router(router)
            app.dependency_overrides[get_db_session] = lambda: Database()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                yield client


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bounds",
    [
        {"date_start": "2026-12-01", "date_end": "2026-12-04"},
        {"date_start": "1405-09-10", "date_end": "1405-09-13"},
        {"date_start": "1405/09/10", "date_end": "20261204"},
        {},
    ],
)
async def test_history_calendar_bounds_and_pages(bounds):
    async with history_client() as client:
        first = await client.get("/history/SAMPLE", params={**bounds, "limit": 2})
        second = await client.get("/history/SAMPLE", params={**bounds, "limit": 2, "offset": 2})
    assert first.status_code == second.status_code == 200
    first_data, second_data = first.json()["data"], second.json()["data"]
    assert first_data["total"] == second_data["total"] == 4
    assert [r["id"] for r in first_data["items"]] == [4, 3]
    assert [r["id"] for r in second_data["items"]] == [2, 1]
    assert first_data["items"][0]["date"] == "14050913"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bounds",
    [
        {"date_start": "2026-11-31"},
        {"date_start": "1405-09-13", "date_end": "2026-12-03"},
    ],
)
async def test_invalid_or_reverse_bounds_rejected(bounds):
    async with history_client() as client:
        response = await client.get("/history/SAMPLE", params=bounds)
    assert response.status_code == 422


def test_trade_day_expression_binds_arguments_in_postgresql():
    from sqlalchemy import select
    from sqlalchemy.dialects import postgresql

    from apps.api.endpoints.brsapi import _daily_trade_day_sql

    compiled = select(_daily_trade_day_sql(HistoricalDailyModel.date)).compile(dialect=postgresql.dialect())
    sql = str(compiled)
    assert "jalali_to_gregorian(" in sql and "make_date(" in sql and " ~ " in sql
    assert "YYYY-MM-DD" in compiled.params.values()
