"""Unit tests for /api/v1/system/health (سلامت داده aggregate).

No live services: DB aggregation helpers, BrsApi sync status, cache and the
WebSocket manager are patched, so this pins the response contract the
/data-health page renders.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from apps.api.endpoints import brsapi, data_admin, system


def _session() -> AsyncMock:
    result = MagicMock()
    result.fetchone.return_value = None
    result.fetchall.return_value = []
    result.scalar.return_value = None
    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)
    return session


def _patch_all(monkeypatch) -> None:
    async def fake_row_estimates(_session):
        return {"quotes": 1000, "gold_macro_indicators": 0}

    async def fake_freshness(_session):
        # Keep the fixture three days old so the expected minor severity does
        # not expire as the calendar advances.
        stale_date = (datetime.now(UTC) - timedelta(days=3)).date().isoformat()
        return {"quotes": stale_date, "gold_macro_indicators": None}

    async def fake_queue_depths():
        return {"queue": 2, "dead_letter": 0}

    async def fake_sync_status(*, session):
        return SimpleNamespace(
            data={
                "symbols": {
                    "status": "ok",
                    "record_count": 10,
                    "last_fetched": "2026-11-26T01:00:00",
                },
                "codal": {
                    "status": "outdated",
                    "record_count": 5,
                    "last_fetched": "2026-11-20T01:00:00",
                },
            }
        )

    monkeypatch.setattr(data_admin, "_get_table_row_estimates", fake_row_estimates)
    monkeypatch.setattr(data_admin, "_get_table_freshness", fake_freshness)
    monkeypatch.setattr(data_admin, "_get_redis_queue_depths", fake_queue_depths)
    monkeypatch.setattr(brsapi, "sync_status", fake_sync_status)

    # Cache: connected, no real Redis call.
    fake_cache = SimpleNamespace(ping=AsyncMock(return_value=True))
    import core.cache

    monkeypatch.setattr(core.cache, "get_cache", lambda: fake_cache)

    # WebSocket manager: no real connections.
    import api.ws_manager

    monkeypatch.setattr(
        api.ws_manager,
        "get_armor_ws_manager",
        lambda: SimpleNamespace(connection_count=lambda: 0),
    )


def test_data_health_returns_metrics_sources_issues(monkeypatch):
    _patch_all(monkeypatch)

    resp = asyncio.run(system.data_health(session=_session()))

    assert resp.success is True
    data = resp.data
    assert data is not None
    assert {"timestamp", "metrics", "sources", "issues"} <= set(data)

    labels = {m["label"] for m in data["metrics"]}
    assert "پایگاه داده اصلی" in labels
    assert "Redis Cache" in labels
    assert "BrsApi" in labels
    assert all(m["status"] in {"healthy", "warning", "error", "unknown"} for m in data["metrics"])

    assert len(data["sources"]) == 2
    by_source = {s["source"]: s for s in data["sources"]}
    assert by_source["TSETMC — نمادها"]["status"] == "connected"
    # Stale rows are degraded, not a lost connection.
    assert by_source["کدال"]["status"] == "degraded"
    assert by_source["TSETMC — نمادها"]["recordsCount"] == 10

    critical = [i for i in data["issues"] if i["severity"] == "critical"]
    assert any("gold_macro_indicators" in i["description"] for i in critical)


def test_data_health_flags_stale_quotes_as_minor(monkeypatch):
    _patch_all(monkeypatch)

    resp = asyncio.run(system.data_health(session=_session()))
    data = resp.data or {}

    minor = [i for i in data["issues"] if i["severity"] == "minor"]
    assert any("quotes" in i["description"] for i in minor)
