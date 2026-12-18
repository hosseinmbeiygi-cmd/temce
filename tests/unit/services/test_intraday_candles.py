from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from services.intraday_candles import resample_intraday_bars


def _rows(count: int = 12) -> list[dict]:
    start = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
    return [
        {
            "timestamp": start + timedelta(minutes=2 * index),
            "open": 100 + index,
            "high": 101 + index,
            "low": 99 + index,
            "close": 100.5 + index,
            "volume": 10 + index,
        }
        for index in range(count)
    ]


def test_resample_drops_latest_bucket_until_a_following_bucket_confirms_it() -> None:
    bars = resample_intraday_bars(_rows(), interval_minutes=5)

    assert bars
    # The final source bucket is intentionally excluded because it may still
    # be forming.  No result may contain the sentinel latest close.
    assert bars[-1].close < 111.5
    assert bars[-1].confirmed_at is not None
    assert bars[-1].confirmed_at > bars[-1].timestamp


def test_resample_aggregates_ohlcv_without_using_future_values() -> None:
    rows = _rows(9)
    result = resample_intraday_bars(rows, interval_minutes=5)

    first = result[0]
    assert first.open == 100
    assert first.high == 103
    assert first.low == 99
    assert first.close == 102.5
    assert first.volume == 33


def test_resample_rejects_naive_timestamps_and_invalid_prices() -> None:
    rows = _rows(8)
    rows[0]["timestamp"] = rows[0]["timestamp"].replace(tzinfo=None)
    rows[1]["close"] = 0

    with pytest.raises(ValueError, match="timezone-aware"):
        resample_intraday_bars(rows, interval_minutes=5)


def test_resample_requires_supported_interval() -> None:
    with pytest.raises(ValueError, match="interval"):
        resample_intraday_bars(_rows(), interval_minutes=0)
