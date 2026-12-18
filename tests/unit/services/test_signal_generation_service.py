from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.result import PaginatedResult, Result
from services.signal_service import SignalService


def _service() -> SignalService:
    return SignalService(signal_repo=MagicMock(), session=MagicMock())


def _engine_patch(*signals: object):
    engine_cls = MagicMock()
    engine = MagicMock()
    engine.generate_all = AsyncMock(return_value=(list(signals), []))
    engine_cls.return_value = engine
    return patch.dict(
        "sys.modules",
        {"services.multi_market_signal_engine": MagicMock(MultiMarketSignalEngine=engine_cls)},
    )


@pytest.mark.asyncio
async def test_signal_generate():
    signal = MagicMock(symbol="فولاد", direction="buy", score=75.0, strength=0.8, confidence=0.7,
                       reason="test", market="stock", price=100.0, change_pct=1.0)
    with _engine_patch(signal):
        result = await _service().generate("فولاد")
    assert result.success
    assert result.value["direction"] == "buy"


@pytest.mark.asyncio
async def test_signal_generate_exposes_fail_closed_lifecycle_for_legacy_buy() -> None:
    signal = MagicMock(
        symbol="فولاد",
        direction="buy",
        score=75.0,
        strength=0.8,
        confidence=0.7,
        reason="test",
        market="stock",
        price=100.0,
        change_pct=1.0,
        bar_confirmed=False,
        bar_close_at=None,
        execution_status=None,
        decision_verdict="release",
    )
    with _engine_patch(signal):
        result = await _service().generate("فولاد")

    assert result.success
    assert result.value["is_actionable"] is False
    assert result.value["confirmation_status"] == "pending"
    assert result.value["decision_verdict"] == "pending_confirmation"


@pytest.mark.asyncio
async def test_signal_list():
    service = _service()
    service.signal_repo.list = AsyncMock(return_value=Result.ok(
        PaginatedResult(items=[], total=0, page=1, page_size=50, total_pages=1)
    ))
    result = await service.list_signals()
    assert result.success
    assert result.value.items == []


@pytest.mark.asyncio
async def test_signal_by_symbol():
    service = _service()
    service.signal_repo.get_by_symbol = AsyncMock(return_value=Result.ok(
        PaginatedResult(items=[], total=0, page=1, page_size=100, total_pages=1)
    ))
    result = await service.get_by_symbol("فولاد")
    assert result.success
    assert result.value == []


@pytest.mark.asyncio
async def test_signal_get():
    service = _service()
    service.signal_repo.get = AsyncMock(return_value=Result.ok(None))
    result = await service.get_signal("sig_001")
    assert result.success
    assert result.value is None


@pytest.mark.asyncio
async def test_signal_bulk_generate():
    signals = [MagicMock(symbol=symbol) for symbol in ("فولاد", "فملی", "وبانک")]
    with _engine_patch(*signals):
        result = await _service().bulk_generate(["فولاد", "فملی", "وبانک"])
    assert result.success
    assert result.value == signals
