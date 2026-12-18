"""Signal confirmation lifecycle contracts.

The live signal feed may contain an in-progress candle.  Such a row can be
shown as a pending observation, but it must not be persisted as a definitive
prediction until its producer explicitly proves the bar is closed.
"""

from __future__ import annotations

from services.signal_lifecycle import (
    confirmation_status,
    is_definitive_signal,
    public_signal_payload,
)


def test_unconfirmed_directional_signal_is_pending_and_not_definitive() -> None:
    assert confirmation_status(False) == "pending"
    assert not is_definitive_signal("buy", False)
    assert not is_definitive_signal("sell", False)


def test_explicitly_confirmed_directional_signal_is_definitive() -> None:
    assert confirmation_status(True, "2026-12-04T12:30:00+03:30") == "confirmed"
    assert is_definitive_signal("buy", True, "2026-12-04T12:30:00+03:30")
    assert is_definitive_signal("sell", True, "2026-12-04T12:30:00Z")


def test_confirmation_without_timezone_aware_close_timestamp_is_pending() -> None:
    assert not is_definitive_signal("buy", True)
    assert not is_definitive_signal("buy", True, "2026-12-04T12:30:00")
    assert not is_definitive_signal("buy", True, "not-a-timestamp")


def test_non_directional_observation_is_not_a_definitive_trade() -> None:
    assert not is_definitive_signal("hold", False)
    assert not is_definitive_signal("wait", True)


def test_public_payload_marks_unconfirmed_direction_as_pending() -> None:
    payload = public_signal_payload(
        {"direction": "buy", "bar_confirmed": False, "decision_verdict": "release"}
    )

    assert payload["confirmation_status"] == "pending"
    assert payload["is_actionable"] is False
    assert payload["decision_verdict"] == "pending_confirmation"
    assert payload["decision_grade"] == "PENDING"


def test_public_payload_keeps_confirmed_direction_actionable() -> None:
    payload = public_signal_payload(
        {
            "direction": "sell",
            "bar_confirmed": True,
            "bar_close_at": "2026-12-04T12:30:00+03:30",
            "execution_status": "tradable",
            "decision_verdict": "release",
        }
    )

    assert payload["confirmation_status"] == "confirmed"
    assert payload["is_actionable"] is True
    assert payload["decision_verdict"] == "release"


def test_public_payload_blocks_confirmed_direction_without_execution_status() -> None:
    payload = public_signal_payload(
        {
            "direction": "buy",
            "bar_confirmed": True,
            "bar_close_at": "2026-12-04T12:30:00+03:30",
            "decision_verdict": "release",
        }
    )

    assert payload["confirmation_status"] == "confirmed"
    assert payload["is_actionable"] is False
    assert payload["decision_verdict"] == "execution_blocked"
    assert payload["decision_grade"] == "BLOCKED"


def test_public_payload_blocks_confirmed_direction_on_halted_symbol() -> None:
    payload = public_signal_payload(
        {
            "direction": "sell",
            "bar_confirmed": True,
            "bar_close_at": "2026-12-04T12:30:00+03:30",
            "execution_status": "halted",
            "decision_verdict": "release",
        }
    )

    assert payload["is_actionable"] is False
    assert payload["decision_verdict"] == "execution_blocked"


def test_public_payload_blocks_confirmed_non_release_decision() -> None:
    payload = public_signal_payload(
        {
            "direction": "buy",
            "bar_confirmed": True,
            "bar_close_at": "2026-12-04T12:30:00+03:30",
            "execution_status": "tradable",
            "decision_verdict": "reject",
            "decision_grade": "REJECT",
        }
    )

    assert payload["is_actionable"] is False
    assert payload["decision_verdict"] == "decision_blocked"
    assert payload["decision_grade"] == "BLOCKED"


def test_public_payload_downgrades_confirmation_without_close_timestamp() -> None:
    payload = public_signal_payload(
        {"direction": "buy", "bar_confirmed": True, "decision_verdict": "release"}
    )

    assert payload["confirmation_status"] == "pending"
    assert payload["is_actionable"] is False
    assert payload["decision_verdict"] == "pending_confirmation"
