"""Fail-closed gap detection and signal-suspension policy.

This module is deliberately provider-agnostic.  It does not fill missing
ticks, infer a timestamp, or claim that a reconnect healed a gap.  A caller
must explicitly acknowledge the historical catch-up boundary before signals
can resume.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any


def _aware(value: datetime, name: str) -> datetime:
    if value.tzinfo is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value


@dataclass(frozen=True)
class DataGap:
    symbol: str
    last_valid_at: datetime | None
    detected_at: datetime
    resumed_at: datetime | None = None
    status: str = "detected"

    @property
    def duration_seconds(self) -> int | None:
        if self.last_valid_at is None or self.resumed_at is None:
            return None
        return max(0, int((self.resumed_at - self.last_valid_at).total_seconds()))


@dataclass(frozen=True)
class GapCatchUpResult:
    """Evidence returned by a historical catch-up worker."""

    completed: bool
    healed_through: datetime | None = None
    rows: int = 0
    reason: str | None = None


async def reconcile_persisted_gap(
    session: Any,
    gap: object,
    *,
    symbol: str,
    resumed_at: datetime,
    catch_up: Callable[[str], Awaitable[GapCatchUpResult]],
) -> GapCatchUpResult:
    """Run a caller-provided historical catch-up and release a persisted gap safely.

    Reconnect only moves the row to ``healing``.  The callback must return an
    explicit, timezone-aware watermark at or after reconnect; otherwise the
    row remains blocked.
    """
    from services.data_gap_store import GapTransitionError, mark_gap_healed, mark_gap_healing

    gap_any: Any = gap
    await mark_gap_healing(session, gap, resumed_at=resumed_at)
    try:
        result = await catch_up(symbol)
    except Exception:  # noqa: BLE001 — keep the signal gate closed on worker failure
        gap_any.reason = "historical catch-up failed"
        await session.flush()
        return GapCatchUpResult(completed=False, reason="historical catch-up failed")

    if not isinstance(result, GapCatchUpResult):
        gap_any.reason = "historical catch-up returned no verifiable result"
        await session.flush()
        return GapCatchUpResult(completed=False, reason="historical catch-up returned no verifiable result")
    if not result.completed or result.healed_through is None:
        return result
    try:
        await mark_gap_healed(session, gap, healed_through=result.healed_through)
    except GapTransitionError as exc:
        gap_any.reason = "historical catch-up watermark is invalid"
        await session.flush()
        return GapCatchUpResult(completed=False, rows=result.rows, reason=str(exc))
    return result


def detect_gap(
    symbol: str,
    last_valid_at: datetime | None,
    resumed_at: datetime | None,
    *,
    max_gap_seconds: int,
) -> DataGap | None:
    """Return a gap only when both timestamps prove it exceeds the threshold."""

    if max_gap_seconds < 0:
        raise ValueError("max_gap_seconds must be non-negative")
    if last_valid_at is None or resumed_at is None:
        return None
    _aware(last_valid_at, "last_valid_at")
    _aware(resumed_at, "resumed_at")
    duration = (resumed_at - last_valid_at).total_seconds()
    if duration <= max_gap_seconds:
        return None
    return DataGap(
        symbol=symbol,
        last_valid_at=last_valid_at,
        detected_at=resumed_at,
        resumed_at=resumed_at,
        status="healing",
    )


class DataGapGate:
    """In-process fail-closed gate for a feed consumer.

    Persistence across workers/restarts is intentionally not faked here.  The
    production caller must persist the same state in the data-gap store before
    using this gate as a distributed release mechanism.
    """

    def __init__(self) -> None:
        self._pending: dict[str, DataGap] = {}

    @staticmethod
    def _symbol(symbol: str) -> str:
        normalized = str(symbol or "").strip()
        if not normalized:
            raise ValueError("symbol is required")
        return normalized

    def record_disconnect(
        self,
        symbol: str,
        *,
        last_valid_at: datetime | None,
        detected_at: datetime,
    ) -> DataGap:
        key = self._symbol(symbol)
        _aware(detected_at, "detected_at")
        if last_valid_at is not None:
            _aware(last_valid_at, "last_valid_at")
        gap = DataGap(
            symbol=key,
            last_valid_at=last_valid_at,
            detected_at=detected_at,
            status="detected" if last_valid_at is not None else "unknown",
        )
        self._pending[key] = gap
        return gap

    def record_reconnect(self, symbol: str, *, resumed_at: datetime) -> DataGap:
        key = self._symbol(symbol)
        _aware(resumed_at, "resumed_at")
        current = self._pending.get(key)
        if current is None:
            current = self.record_disconnect(key, last_valid_at=None, detected_at=resumed_at)
        updated = replace(current, resumed_at=resumed_at, status="healing")
        self._pending[key] = updated
        return updated

    def mark_healed(self, symbol: str, *, healed_through: datetime) -> bool:
        key = self._symbol(symbol)
        _aware(healed_through, "healed_through")
        current = self._pending.get(key)
        if current is None or current.resumed_at is None or healed_through < current.resumed_at:
            return False
        del self._pending[key]
        return True

    def can_emit(self, symbol: str) -> bool:
        return self._symbol(symbol) not in self._pending

    def pending(self, symbol: str) -> DataGap | None:
        return self._pending.get(self._symbol(symbol))


__all__ = ["DataGap", "DataGapGate", "GapCatchUpResult", "detect_gap", "reconcile_persisted_gap"]
