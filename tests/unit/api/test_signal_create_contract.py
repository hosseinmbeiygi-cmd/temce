from __future__ import annotations

import pytest

from apps.api.endpoints.signals import create_signal
from core.result import Result


class _FakeSignalService:
    def __init__(self) -> None:
        self.payload: dict[str, object] | None = None

    async def create(self, **payload: object) -> Result[dict[str, object]]:
        self.payload = payload
        return Result.ok(payload)


@pytest.mark.asyncio
async def test_create_signal_normalizes_legacy_payload() -> None:
    service = _FakeSignalService()

    response = await create_signal(
        instrument_id="instrument-1",
        body={"signal": "buy", "strength": 0.8, "source": "legacy"},
        service=service,  # type: ignore[arg-type]
    )

    assert response.success is True
    assert service.payload == {
        "instrument_id": "instrument-1",
        "signal_type": "bullish",
        "confidence": 0.8,
        "source": "legacy",
    }


@pytest.mark.asyncio
async def test_create_signal_rejects_missing_direction_without_calling_service() -> None:
    service = _FakeSignalService()

    response = await create_signal(
        instrument_id="instrument-1",
        body={"source": "manual"},
        service=service,  # type: ignore[arg-type]
    )

    assert response.success is False
    assert service.payload is None
    assert response.error == {"message": "signal_type is required"}
