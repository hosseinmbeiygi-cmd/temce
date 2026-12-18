"""Fail-closed classification of historical quote execution provenance.

The classifier deliberately returns ``unknown`` whenever the provider did not
give enough state/order-book evidence.  A signal outcome must not assume a
fill merely because OHLC touched a level.
"""

from __future__ import annotations

import math
from typing import Any

EXECUTION_TRADABLE = "tradable"
EXECUTION_HALTED = "halted"
EXECUTION_LOCKED_BUY_QUEUE = "locked_buy_queue"
EXECUTION_LOCKED_SELL_QUEUE = "locked_sell_queue"
EXECUTION_UNKNOWN = "unknown"

_ALLOWED_STATES = ("مجاز", "باز", "open", "allowed", "trading")
_HALTED_MARKERS = ("ممنوع", "متوقف", "تعلیق", "halt", "suspend", "closed")


def _text(value: Any) -> str:
    return str(value or "").strip().casefold()


def _positive_number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) and result > 0 else None


def _at_limit(price: float | None, limit: float | None) -> bool:
    if price is None or limit is None:
        return False
    tolerance = max(1e-9, abs(limit) * 1e-6)
    return abs(price - limit) <= tolerance


def classify_execution_status(
    *,
    state: Any,
    price: Any,
    low_limit: Any,
    high_limit: Any,
    bid_volume: Any,
    ask_volume: Any,
) -> str:
    """Classify whether a dated quote can support a fill assumption.

    ``tradable`` means only that the provider reported an allowed state and a
    two-sided book away from a detected price limit.  It is not a guarantee of
    execution.  Missing provider state is always ``unknown``.
    """

    state_text = _text(state)
    if not state_text:
        return EXECUTION_UNKNOWN
    if any(marker in state_text for marker in _HALTED_MARKERS):
        return EXECUTION_HALTED
    if not any(token in state_text for token in _ALLOWED_STATES):
        return EXECUTION_UNKNOWN

    last_price = _positive_number(price)
    low = _positive_number(low_limit)
    high = _positive_number(high_limit)
    bid = _positive_number(bid_volume) or 0.0
    ask = _positive_number(ask_volume) or 0.0
    if last_price is None or low is None or high is None:
        return EXECUTION_UNKNOWN

    if _at_limit(last_price, high) and bid > 0 and ask == 0:
        return EXECUTION_LOCKED_BUY_QUEUE
    if _at_limit(last_price, low) and ask > 0 and bid == 0:
        return EXECUTION_LOCKED_SELL_QUEUE
    if bid > 0 and ask > 0:
        return EXECUTION_TRADABLE
    # A one-sided book away from a limit is insufficient proof of fillability.
    return EXECUTION_UNKNOWN


__all__ = [
    "EXECUTION_HALTED",
    "EXECUTION_LOCKED_BUY_QUEUE",
    "EXECUTION_LOCKED_SELL_QUEUE",
    "EXECUTION_TRADABLE",
    "EXECUTION_UNKNOWN",
    "classify_execution_status",
]
