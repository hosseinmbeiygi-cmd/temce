"""HTTP regression test for the mounted stock screener."""

from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient


@pytest.mark.asyncio
async def test_screener_returns_scored_market_snapshot(monkeypatch):
    from apps.api.app import app
    from apps.api.dependencies import get_current_user, get_replica_session
    from apps.api.endpoints import screener
    from brsapi.services.query_service import BrsApiQueryService
    from core.config import settings

    snapshot = {"symbol": "SCREEN-TEST", "price_last": 1250, "price_close": 1250, "trade_volume": 3000}
    monkeypatch.setattr(BrsApiQueryService, "get_enriched_snapshots", AsyncMock(return_value=[snapshot]))
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: {"roles": ["user"]})
    monkeypatch.setitem(app.dependency_overrides, get_replica_session, lambda: None)
    monkeypatch.setattr(screener, "_CACHE", {})

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            f"{settings.api_prefix}/screener",
            params={"sort_by": "smc_score", "sort_order": "desc", "limit": 10},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True, body.get("error")
    assert body["data"]["total"] == 1
    (item,) = body["data"]["items"]
    assert item["symbol"] == "SCREEN-TEST"
    assert item["volume"] == 3000
    assert 0 <= item["smc_score"] <= 1
