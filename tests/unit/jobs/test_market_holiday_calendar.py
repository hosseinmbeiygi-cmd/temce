from __future__ import annotations

import json
from datetime import date, datetime

from jobs.market_hours import (
    is_market_holiday_calendar_covered,
    is_market_holiday_calendar_verified,
    load_market_holidays,
    tehran_market_open_for_decision,
)


def test_load_market_holidays_converts_jalali_and_accepts_gregorian(tmp_path) -> None:
    path = tmp_path / "holidays.json"
    path.write_text(
        json.dumps(["1403-01-01", "2026-01-06"]),
        encoding="utf-8",
    )

    holidays = load_market_holidays(path)

    assert date(2024, 3, 20) in holidays
    assert date(2026, 1, 6) in holidays


def test_decision_gate_closes_on_loaded_holiday(tmp_path) -> None:
    path = tmp_path / "holidays.json"
    path.write_text(json.dumps(["2026-01-05"]), encoding="utf-8")

    assert tehran_market_open_for_decision(
        datetime(2026, 1, 5, 10, 0),
        holidays=load_market_holidays(path),
    ) is False


def test_decision_gate_blocks_preopen_and_opens_at_continuous_session() -> None:
    preopen = datetime(2026, 1, 5, 8, 59)
    continuous_open = datetime(2026, 1, 5, 9, 0)

    assert tehran_market_open_for_decision(preopen, holidays=set()) is False
    assert tehran_market_open_for_decision(continuous_open, holidays=set()) is True


def test_unverified_calendar_metadata_is_not_treated_as_complete(tmp_path) -> None:
    path = tmp_path / "unverified.json"
    path.write_text(json.dumps({"verified": False, "holidays": []}), encoding="utf-8")
    assert is_market_holiday_calendar_verified(path) is False


def test_date_outside_verified_calendar_coverage_is_not_treated_as_open() -> None:
    assert is_market_holiday_calendar_verified() is True
    assert is_market_holiday_calendar_covered(date(2026, 1, 5)) is False
    assert tehran_market_open_for_decision(datetime(2026, 1, 5, 10, 0)) is None


def test_official_1405_calendar_has_versioned_provenance_and_full_coverage() -> None:
    assert is_market_holiday_calendar_verified() is True
    holidays = load_market_holidays()
    assert len(holidays) == 26
    assert date(2026, 3, 21) in holidays
    assert date(2027, 3, 20) in holidays


def test_versioned_calendar_metadata_can_release_verification(tmp_path) -> None:
    path = tmp_path / "verified-holidays.json"
    path.write_text(
        json.dumps(
            {
                "verified": True,
                "source": "operator-approved-official-calendar",
                "version": "1405.v1",
                "coverage": {"from": "1405-01-01", "to": "1405-12-29"},
                "holidays": ["1405-01-01"],
            }
        ),
        encoding="utf-8",
    )

    assert is_market_holiday_calendar_verified(path) is True
    assert date(2026, 3, 21) in load_market_holidays(path)
