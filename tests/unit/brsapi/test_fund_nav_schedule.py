from __future__ import annotations

from datetime import datetime, time

import pytest

from brsapi.fund_nav_schedule import (
    DEFAULT_FUND_NAV_SESSION,
    FundNavSession,
    fund_nav_session_for,
    is_fund_nav_open,
    load_fund_nav_sessions,
    open_fund_symbols,
)


def test_default_session_covers_regular_fund_hours_only() -> None:
    assert is_fund_nav_open(datetime(2026, 12, 5, 10, 0), holidays=set()) is True
    assert is_fund_nav_open(datetime(2026, 12, 5, 13, 0), holidays=set()) is False
    assert FundNavSession(time(9, 0), time(12, 30)) == DEFAULT_FUND_NAV_SESSION


def test_configured_late_fund_session_is_used() -> None:
    sessions = {"صندوق_دیر": FundNavSession(time(12, 30), time(18, 0))}

    assert is_fund_nav_open(
        datetime(2026, 12, 5, 17, 59),
        symbol="صندوق_دیر",
        sessions=sessions,
        holidays=set(),
    ) is True
    assert is_fund_nav_open(
        datetime(2026, 12, 5, 10, 0),
        symbol="صندوق_دیر",
        sessions=sessions,
        holidays=set(),
    ) is False


def test_weekend_and_holiday_are_closed_even_inside_session() -> None:
    assert is_fund_nav_open(datetime(2026, 12, 4, 10, 0), holidays=set()) is False
    assert is_fund_nav_open(
        datetime(2026, 12, 5, 10, 0), holidays={datetime(2026, 12, 5).date()}
    ) is False


def test_uncovered_calendar_date_is_closed_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    import brsapi.fund_nav_schedule as schedule

    monkeypatch.setattr(schedule, "is_market_holiday_calendar_verified", lambda: True)
    monkeypatch.setattr(schedule, "is_market_holiday_calendar_covered", lambda _target: False)
    monkeypatch.setattr(schedule, "load_market_holidays", lambda: frozenset())

    current = datetime(2027, 3, 20, 10, 0)
    assert schedule.is_tehran_market_day(current) is False
    assert schedule.is_fund_nav_open(current, symbol="fund") is False


def test_invalid_external_schedule_is_rejected() -> None:
    with pytest.raises(ValueError):
        load_fund_nav_sessions('{"صندوق": {"open": "18:00", "close": "09:00"}}')


def test_open_fund_symbols_are_filtered_per_symbol() -> None:
    sessions = {"late": FundNavSession(time(12, 30), time(18, 0))}
    assert open_fund_symbols(
        ["regular", "late"],
        datetime(2026, 12, 5, 13, 0),
        sessions=sessions,
        holidays=set(),
    ) == ["late"]


def test_symbol_specific_metadata_overrides_default_session() -> None:
    session = fund_nav_session_for("late", metadata={"nav_open_time": "12:30", "nav_close_time": "18:00"})
    assert session == FundNavSession(time(12, 30), time(18, 0))
