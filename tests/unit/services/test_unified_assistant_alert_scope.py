from __future__ import annotations

from types import SimpleNamespace

import pytest

from services.unified_assistant_service import UnifiedAssistantService


class _AlertService:
    def __init__(self) -> None:
        self.list_user_id: str | None = None
        self.create_user_id: str | None = None

    async def list_alerts(self, *, page: int, page_size: int, user_id: str | None = None):
        self.list_user_id = user_id
        return SimpleNamespace(
            success=True,
            value={"items": [{"symbol": "فولاد", "alert_type": "price_above", "condition": {"threshold": 5000}, "enabled": True}]},
        )

    async def create_alert(self, *, user_id: str, **_kwargs):
        self.create_user_id = user_id
        return SimpleNamespace(success=True)


@pytest.mark.asyncio
async def test_assistant_scopes_alert_reads_and_writes_to_authenticated_user() -> None:
    service = _AlertService()
    assistant = UnifiedAssistantService(alert_service=service, user_id="user-a")

    listed = await assistant._handle_alerts_list()
    created = await assistant._handle_alert_add(
        {"symbol": "فولاد", "field": "price", "condition": "above", "threshold": 5000},
        "هشدار فولاد price above 5000",
    )

    assert service.list_user_id == "user-a"
    assert service.create_user_id == "user-a"
    assert listed["type"] == "alerts"
    assert created["type"] == "action"


@pytest.mark.asyncio
async def test_assistant_refuses_alert_access_without_user_scope() -> None:
    service = _AlertService()
    assistant = UnifiedAssistantService(alert_service=service)

    listed = await assistant._handle_alerts_list()
    created = await assistant._handle_alert_add(
        {"symbol": "فولاد", "field": "price", "condition": "above", "threshold": 5000},
        "هشدار فولاد price above 5000",
    )

    assert service.list_user_id is None
    assert service.create_user_id is None
    assert listed["type"] == "error"
    assert created["type"] == "error"
