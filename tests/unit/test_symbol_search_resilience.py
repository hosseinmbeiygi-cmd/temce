from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from apps.api.endpoints import symbol_search
from domain.instruments import symbol_catalog


@pytest.mark.parametrize("query", ["\u0643\u06af\u0644", "\u06a9\u06af\u0644"])
def test_arabic_and_persian_kaf_find_unchanged_canonical_ticker(query):
    assert symbol_catalog.search(query, limit=1)[0]["symbol"] == "\u06a9\u06af\u0644"


def test_company_name_search_accepts_joiner_and_arabic_kaf():
    q = "\u0641\u0648\u0644\u0627\u062f\u200c\u0645\u0628\u0627\u0631\u0643\u0647"
    assert any(r["symbol"] == "\u0641\u0648\u0644\u0627\u062f" for r in symbol_catalog.search(q))


def test_exact_ticker_ranks_first_and_finglish_still_works():
    ticker = "\u0641\u0648\u0644\u0627\u062f"
    assert symbol_catalog.search(ticker, limit=1)[0]["symbol"] == ticker
    assert any(r["symbol"] == ticker for r in symbol_catalog.search("foolad"))


@pytest.mark.asyncio
async def test_http_search_and_query_validation_work_with_db_down(monkeypatch):
    app = FastAPI()
    app.include_router(symbol_search.router, prefix="/symbols")
    enrich = AsyncMock(side_effect=OSError("database unavailable"))
    monkeypatch.setattr(symbol_search, "_enrich_symbols", enrich)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        reply = await client.get("/symbols/search", params={"q": "folad"})
        assert reply.status_code == 200 and reply.json()["success"]
        assert any(r["symbol"] == "\u0641\u0648\u0644\u0627\u062f" for r in reply.json()["data"])
        assert (await client.get("/symbols/search")).status_code == 422
        assert (await client.get("/symbols/search", params={"q": "  "})).json()["data"] == []
    enrich.assert_awaited_once()


@pytest.mark.asyncio
async def test_db_only_exact_match_can_rank_above_static_candidates(monkeypatch):
    enrich = AsyncMock(return_value=[{"symbol": "FOOLAD", "name": "Exact code", "sector": ""}])
    monkeypatch.setattr(symbol_search, "_enrich_symbols", enrich)
    result = await symbol_search.search_symbols("foolad", limit=1)
    assert (result.data or [])[0]["symbol"] == "FOOLAD"
