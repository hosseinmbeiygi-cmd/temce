"""Contract tests for the dashboard health report envelope."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest


class _SessionContext:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def execute(self, _statement):
        return None


@pytest.mark.asyncio
async def test_full_health_returns_report_envelope_when_optional_provider_is_down():
    """A 200 health report must remain renderable when BrsAPI is unavailable."""

    from apps.api.endpoints.health import full_health

    cache = SimpleNamespace(is_connected=True, ping=AsyncMock(return_value=True))
    client = SimpleNamespace(is_ready=False)

    with (
        patch("core.database.async_session_factory", return_value=_SessionContext()),
        patch("core.cache.get_cache", return_value=cache),
        patch("brsapi.client.get_client", new=AsyncMock(return_value=client)),
    ):
        response = await full_health()

    assert response.success is True
    assert response.data is not None
    assert response.data["status"] == "degraded"
    assert response.data["checks"]["database"]["status"] == "ok"
    assert response.data["checks"]["redis"]["status"] == "ok"
    assert response.data["checks"]["brsapi"]["status"] == "down"
