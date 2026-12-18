"""Durable data-gap lifecycle operations.

This module deliberately does not infer missing timestamps or repair market
data.  The caller must provide an observed reconnect and a proven catch-up
watermark before a gap can become ``healed``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from services.data_layer import DataGapModel


class GapTransitionError(ValueError):
    """Raised when a data-gap lifecycle transition would release data too early."""


def transition_gap_status(status: str, event: str) -> str | None:
    transitions = {
        ("clear", "disconnect"): "open",
        ("open", "reconnect"): "healing",
        ("unknown", "reconnect"): "healing",
        ("healing", "healed"): "healed",
    }
    return transitions.get((status, event))


async def record_open_gap(session: Any, symbol: str, reason: str, *, source: str | None = None,
                          detected_at: datetime | None = None, last_valid_at: datetime | None = None,
                          instrument_id: str | None = None) -> DataGapModel:
    """Persist an observed source failure; transaction ownership stays with the caller."""
    gap = DataGapModel(symbol=symbol, instrument_id=instrument_id, reason=reason[:100],
                       status="open", source=source, detected_at=detected_at,
                       last_valid_at=last_valid_at)
    session.add(gap)
    await session.flush()
    return gap


async def mark_gap_healing(session: Any, gap: Any, *, resumed_at: datetime) -> Any:
    """Mark reconnect as observed, but keep signal generation suspended."""
    if getattr(gap, "status", None) not in {"open", "unknown"}:
        raise GapTransitionError("gap can enter healing only from open or unknown")
    gap.status = "healing"
    gap.resumed_at = resumed_at
    await session.flush()
    return gap


async def mark_gap_healed(session: Any, gap: Any, *, healed_through: datetime) -> Any:
    """Release the gap only after reconnect and an explicit catch-up watermark."""
    resumed_at = getattr(gap, "resumed_at", None)
    if getattr(gap, "status", None) != "healing" or resumed_at is None:
        raise GapTransitionError("gap cannot be healed before reconnect and catch-up")
    if healed_through < resumed_at:
        raise GapTransitionError("healed watermark precedes reconnect")
    gap.status = "healed"
    gap.healed_through = healed_through
    await session.flush()
    return gap
