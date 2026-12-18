from __future__ import annotations

import pytest

from apps.api.endpoints.indicators import create_indicator
from core.result import Result


class _FakeAnalyticsService:
    def __init__(self) -> None:
        self.payload: dict[str, object] | None = None

    async def create(self, **payload: object) -> Result[dict[str, object]]:
        self.payload = payload
        return Result.ok(payload)


@pytest.mark.asyncio
async def test_create_indicator_uses_path_name_once() -> None:
    service = _FakeAnalyticsService()

    response = await create_indicator(
        instrument_id="instrument-1",
        name="sma",
        body={"name": "sma", "params": {"period": 20}},
        service=service,  # type: ignore[arg-type]
    )

    assert response.success is True
    assert service.payload == {
        "instrument_id": "instrument-1",
        "name": "sma",
        "parameters": {"period": 20},
    }
