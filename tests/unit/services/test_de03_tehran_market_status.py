from datetime import datetime
from unittest.mock import patch

from jobs.market_hours import tehran_market_open_for_decision


def test_tehran_decision_clock_is_open_inside_stock_window() -> None:
    monday = datetime(2026, 1, 5, 10, 0)
    assert tehran_market_open_for_decision(monday, holidays=set()) is True


def test_tehran_decision_clock_is_closed_on_iranian_weekend() -> None:
    friday = datetime(2026, 1, 9, 10, 0)
    assert tehran_market_open_for_decision(friday, holidays=set()) is False


def test_tehran_decision_clock_fails_closed_when_timezone_lookup_fails() -> None:
    with patch("jobs.market_hours._now_tehran", side_effect=RuntimeError("clock unavailable")):
        assert tehran_market_open_for_decision() is None
