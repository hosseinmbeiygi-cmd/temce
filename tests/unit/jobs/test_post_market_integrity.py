from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jobs.post_market_integrity import audit_historical_daily, audit_market_records


def test_audit_reports_duplicates_invalid_ohlcv_and_large_gap() -> None:
    rows = [
        {
            "symbol": "فملی",
            "gregorian_date": date(2026, 12, 1),
            "open": 100,
            "high": 110,
            "low": 95,
            "close": 105,
            "volume": 10,
        },
        {
            "symbol": "فملی",
            "gregorian_date": date(2026, 12, 1),
            "open": 100,
            "high": 110,
            "low": 95,
            "close": 105,
            "volume": 10,
        },
        {
            "symbol": "فملی",
            "gregorian_date": date(2026, 12, 10),
            "open": 200,
            "high": 190,
            "low": 210,
            "close": 0,
            "volume": -1,
            "previous_close": 105,
        },
    ]

    report = audit_market_records(rows, market="stock", max_gap_days=7)

    assert report.checked == 3
    assert report.valid == 1
    assert report.counts == {
        "duplicate": 1,
        "missing_date": 1,
        "non_positive_price": 1,
        "negative_volume": 1,
        "ohlc_order": 1,
        "price_jump": 1,
    }
    assert report.ok is False


def test_audit_accepts_corporate_action_jump_when_explicitly_marked() -> None:
    rows = [
        {
            "symbol": "خودرو",
            "gregorian_date": date(2026, 12, 1),
            "open": 100,
            "high": 105,
            "low": 95,
            "close": 100,
            "volume": 100,
        },
        {
            "symbol": "خودرو",
            "gregorian_date": date(2026, 12, 2),
            "open": 40,
            "high": 42,
            "low": 38,
            "close": 40,
            "volume": 100,
            "previous_close": 100,
            "has_corporate_action": True,
        },
    ]

    report = audit_market_records(rows, market="stock")

    assert report.ok is True
    assert report.counts == {}


def test_audit_does_not_invent_gaps_for_weekend_length_intervals() -> None:
    rows = [
        {
            "symbol": "شستا",
            "gregorian_date": date(2026, 12, 2),
            "open": 100,
            "high": 101,
            "low": 99,
            "close": 100,
            "volume": 1,
        },
        {
            "symbol": "شستا",
            "gregorian_date": date(2026, 12, 9),
            "open": 100,
            "high": 101,
            "low": 99,
            "close": 100,
            "volume": 1,
        },
    ]

    report = audit_market_records(rows, market="stock", max_gap_days=7)

    assert report.ok is True
    assert "missing_date" not in report.counts


def test_audit_rejects_incomplete_ohlc_rows() -> None:
    report = audit_market_records(
        [
            {
                "symbol": "فملی",
                "gregorian_date": date(2026, 12, 2),
                "open": 100,
                "high": None,
                "low": 99,
                "close": 100,
                "volume": 10,
            }
        ]
    )

    assert report.ok is False
    assert report.valid == 0
    assert report.counts == {"missing_ohlc": 1}
    assert report.issues[0].details == {"fields": ["high"]}



def _historical_row(trade_date: str, fetch_date: date | None) -> dict:
    return {
        "symbol": "SAMPLE",
        "date": trade_date,
        "gregorian_date": fetch_date,
        "open": 100,
        "high": 105,
        "low": 95,
        "close": 102,
        "volume": 10,
    }


async def _run_history_audit(rows: list[dict]):
    result = SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: rows))
    session = SimpleNamespace(execute=AsyncMock(return_value=result))
    report = await audit_historical_daily(session, max_gap_days=1)
    session.execute.assert_awaited_once()
    return report


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("second_date", "first_fetch", "second_fetch"),
    [
        ("1405-09-11", date(2026, 12, 11), date(2026, 12, 11)),
        ("1405-09-11", date(2026, 12, 1), date(2026, 12, 20)),
        ("2026-12-02", None, None),
    ],
)
async def test_history_audit_dates_use_trade_dates(second_date, first_fetch, second_fetch):
    rows = [_historical_row("1405-09-10", first_fetch), _historical_row(second_date, second_fetch)]

    report = await _run_history_audit(rows)

    assert report.source == "brsapi_historical_daily"
    assert report.ok
    assert report.checked == report.valid == 2
    assert rows[0]["date"] == "1405-09-10"
    assert rows[0]["gregorian_date"] == first_fetch


@pytest.mark.asyncio
async def test_history_audit_detects_same_trade_day_across_calendars():
    report = await _run_history_audit([
        _historical_row("1405-09-10", date(2026, 12, 2)),
        _historical_row("2026/12/01", date(2026, 12, 3)),
    ])

    assert report.counts == {"duplicate": 1}
    assert report.issues[0].key == "2026-12-01"


@pytest.mark.asyncio
async def test_history_audit_holds_invalid_date_without_echoing_raw_value():
    report = await _run_history_audit([
        _historical_row("private/unverified/trade-date", date(2026, 12, 11)),
        _historical_row("", date(2026, 12, 20)),
    ])

    assert report.counts == {"invalid_date": 2}
    assert report.checked == 2 and report.valid == 0
    assert [issue.key for issue in report.issues] == ["unverified-date:1", "unverified-date:2"]
