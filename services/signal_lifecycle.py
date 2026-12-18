"""Server-side signal confirmation lifecycle.

Directional signals are actionable only when the producer explicitly proves
that the source bar is closed.  Missing confirmation is deliberately treated
as pending; a client-side flag or a human-readable confirmation note cannot
make a signal definitive.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

_DIRECTIONAL = frozenset({"buy", "sell"})


def has_valid_bar_close_at(value: Any) -> bool:
    """Return whether ``value`` is an explicit, timezone-aware close time.

    A boolean producer flag without a timestamp is not auditable enough to
    make a directional signal definitive.  ``Z`` is accepted as UTC; naive
    timestamps are rejected so Tehran/local-time ambiguity cannot leak into
    the lifecycle decision.
    """

    if not isinstance(value, str) or not value.strip():
        return False
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def confirmation_status(bar_confirmed: bool, bar_close_at: Any = None) -> str:
    """Return the stable API label for a signal's candle lifecycle."""

    return "confirmed" if bar_confirmed is True and has_valid_bar_close_at(bar_close_at) else "pending"


def is_definitive_signal(
    direction: str | None,
    bar_confirmed: bool,
    bar_close_at: Any = None,
) -> bool:
    """Whether a signal may be persisted/released as a trade direction.

    ``bar_confirmed`` must be the server-side producer assertion and
    ``bar_close_at`` must be a timezone-aware ISO-8601 timestamp.  Hold/wait
    observations are never definitive trades, even if their source bar is
    closed.
    """

    return (
        direction in _DIRECTIONAL
        and bar_confirmed is True
        and has_valid_bar_close_at(bar_close_at)
    )


def is_execution_allowed(direction: str | None, execution_status: Any = None) -> bool:
    """Require an explicit tradable state for directional signals."""

    return direction not in _DIRECTIONAL or execution_status == "tradable"


def is_released_decision(direction: str | None, decision_verdict: Any = None) -> bool:
    """Require the decision engine's explicit release for trade directions."""

    return direction not in _DIRECTIONAL or decision_verdict == "release"


def public_signal_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Annotate an API signal without allowing an unconfirmed release.

    The caller may provide a rich payload, but the lifecycle fields are
    recomputed from the server-side ``bar_confirmed`` value.  This keeps a
    stale cached verdict from presenting an in-progress candle as actionable.
    """

    result = dict(payload)
    direction = result.get("direction")
    confirmed = result.get("bar_confirmed") is True
    bar_close_at = result.get("bar_close_at")
    result["confirmation_status"] = confirmation_status(confirmed, bar_close_at)
    lifecycle_confirmed = is_definitive_signal(direction, confirmed, bar_close_at)
    execution_allowed = is_execution_allowed(direction, result.get("execution_status"))
    decision_released = is_released_decision(direction, result.get("decision_verdict"))
    result["is_actionable"] = lifecycle_confirmed and execution_allowed and decision_released
    if direction in _DIRECTIONAL and not result["is_actionable"]:
        if not lifecycle_confirmed:
            result["decision_verdict"] = "pending_confirmation"
            result["decision_grade"] = "PENDING"
        elif not decision_released and execution_allowed:
            result["decision_verdict"] = "decision_blocked"
            result["decision_grade"] = "BLOCKED"
        else:
            result["decision_verdict"] = "execution_blocked"
            result["decision_grade"] = "BLOCKED"
    return result

