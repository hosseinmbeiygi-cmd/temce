from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


@pytest.mark.asyncio
async def test_assistant_endpoint_passes_trusted_tenant_to_alert_service(monkeypatch) -> None:
    from apps.api.endpoints import assistant as endpoint
    from schemas.common.responses import ApiResponse

    seen: dict[str, object] = {}

    class _AlertService:
        def __init__(self, session, tenant_id=None):
            seen["alert_session"] = session
            seen["alert_tenant_id"] = tenant_id

    class _Assistant:
        def __init__(self, **kwargs):
            seen["assistant_tenant_id"] = kwargs.get("tenant_id")

        async def process(self, message):
            seen["message"] = message
            return {"text": "ok", "type": "text"}

    monkeypatch.setattr("services.alert_service.AlertService", _AlertService)
    monkeypatch.setattr("services.unified_assistant_service.UnifiedAssistantService", _Assistant)

    session = MagicMock()
    response = await endpoint.assistant_execute(
        body=endpoint.AssistantExecuteRequest(message="لیست هشدارها"),
        current_user={"sub": "user-a"},
        brsapi=object(),
        market_service=object(),
        watchlist_service=object(),
        backtest_service=object(),
        inference_service=object(),
        session=session,
        context=SimpleNamespace(tenant_id="tenant-a"),
    )

    assert isinstance(response, ApiResponse)
    assert response.success is True
    assert seen == {
        "alert_session": session,
        "alert_tenant_id": "tenant-a",
        "assistant_tenant_id": "tenant-a",
        "message": "لیست هشدارها",
    }
