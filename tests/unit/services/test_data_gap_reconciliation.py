from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from services.data_gap_reconciliation import (
    DataGapGate,
    GapCatchUpResult,
    detect_gap,
    reconcile_persisted_gap,
)


def test_detect_gap_requires_a_real_interval_and_aware_timestamps() -> None:
    last_valid = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
    resumed = last_valid + timedelta(seconds=61)

    gap = detect_gap("فملی", last_valid, resumed, max_gap_seconds=60)

    assert gap is not None
    assert gap.duration_seconds == 61
    assert gap.symbol == "فملی"


def test_gate_stays_suspended_until_reconciliation_is_explicit() -> None:
    gate = DataGapGate()
    last_valid = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
    resumed = last_valid + timedelta(minutes=5)

    gate.record_disconnect("شستا", last_valid_at=last_valid, detected_at=last_valid + timedelta(seconds=1))
    gate.record_reconnect("شستا", resumed_at=resumed)

    assert gate.can_emit("شستا") is False
    assert gate.pending("شستا").status == "healing"

    gate.mark_healed("شستا", healed_through=resumed - timedelta(seconds=1))
    assert gate.can_emit("شستا") is False

    gate.mark_healed("شستا", healed_through=resumed)
    assert gate.can_emit("شستا") is True
    assert gate.pending("شستا") is None


def test_gate_is_symbol_scoped_and_does_not_invent_a_last_tick() -> None:
    gate = DataGapGate()
    now = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)

    gate.record_disconnect("فولاد", last_valid_at=None, detected_at=now)

    assert gate.can_emit("فولاد") is False
    assert gate.can_emit("فملی") is True
    assert gate.pending("فولاد").status == "unknown"


class _Session:
    def __init__(self) -> None:
        self.flushes = 0

    async def flush(self) -> None:
        self.flushes += 1


@pytest.mark.asyncio
async def test_persisted_gap_reconciler_heals_only_after_explicit_watermark() -> None:
    session = _Session()
    gap = type("Gap", (), {"status": "open", "resumed_at": None, "healed_through": None})()
    resumed = datetime(2026, 12, 4, 9, 5, tzinfo=UTC)
    healed_through = datetime(2026, 12, 4, 9, 6, tzinfo=UTC)
    calls: list[str] = []

    async def catch_up(symbol: str) -> GapCatchUpResult:
        calls.append(symbol)
        return GapCatchUpResult(completed=True, healed_through=healed_through, rows=12)

    result = await reconcile_persisted_gap(
        session, gap, symbol="فملی", resumed_at=resumed, catch_up=catch_up,
    )

    assert result.completed is True
    assert calls == ["فملی"]
    assert gap.status == "healed"
    assert gap.healed_through == healed_through


@pytest.mark.asyncio
async def test_persisted_gap_reconciler_keeps_healing_on_fetch_failure() -> None:
    session = _Session()
    gap = type("Gap", (), {"status": "open", "resumed_at": None, "healed_through": None, "reason": "source down"})()

    async def catch_up(_symbol: str) -> GapCatchUpResult:
        raise TimeoutError("historical source unavailable")

    result = await reconcile_persisted_gap(
        session, gap, symbol="فملی", resumed_at=datetime(2026, 12, 4, 9, 5, tzinfo=UTC), catch_up=catch_up,
    )

    assert result.completed is False
    assert gap.status == "healing"
    assert gap.healed_through is None
    assert "failed" in (result.reason or "")

