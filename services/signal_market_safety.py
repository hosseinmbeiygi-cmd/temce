"""Small, provider-neutral execution-safety classifiers for signal inputs."""

from __future__ import annotations

from typing import Any

_DIRECTIONAL = frozenset({"buy", "sell"})
_HALT_MARKERS = (
    "ممنوع",
    "متوقف",
    "halt",
    "suspend",
    "closed",
    "وقف",
)
_OPEN_MARKERS = ("مجاز", "allowed", "open", "tradable")


def _positive(value: Any) -> bool:
    try:
        return float(value or 0) > 0
    except (TypeError, ValueError):
        return False


def classify_execution_state(
    direction: str,
    *,
    state: str | None = None,
    bid_price: float | None = None,
    bid_volume: float | None = None,
    ask_price: float | None = None,
    ask_volume: float | None = None,
) -> str:
    """Classify whether a directional signal can be treated as executable.

    ``unknown`` is deliberate: missing provider state or an incomplete book is
    never silently converted to ``tradable``. Queue labels are directional and
    only require a positive side with the opposite price side empty.
    """

    if direction not in _DIRECTIONAL:
        return "not_directional"

    normalized_state = str(state or "").strip().casefold()
    if not normalized_state:
        return "unknown"
    if any(marker in normalized_state for marker in _HALT_MARKERS):
        return "halted"
    if not any(marker in normalized_state for marker in _OPEN_MARKERS):
        return "unknown"

    bid_present = _positive(bid_price) and _positive(bid_volume)
    ask_present = _positive(ask_price) and _positive(ask_volume)

    if direction == "buy" and bid_present and not ask_present:
        return "locked_buy_queue"
    if direction == "sell" and ask_present and not bid_present:
        return "locked_sell_queue"
    if bid_present and ask_present:
        return "tradable"
    return "unknown"
