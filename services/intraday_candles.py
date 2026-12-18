"""Safe resampling for the live TSETMC two-minute candle feed.

The provider's realtime series may contain a still-forming final bucket.  This
module deliberately removes that bucket and only returns bars for which a
following source bucket has been observed.  Signal producers can therefore
use the returned ``confirmed_at`` as an auditable close confirmation instead
of guessing from the wall clock.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any


@dataclass(frozen=True)
class IntradayBar:
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int
    confirmed_at: datetime


def _as_float(value: Any) -> float:
    """Convert a provider value while keeping the nullable input contract explicit."""
    if value is None:
        raise TypeError("missing numeric value")
    return float(value)


def resample_intraday_bars(
    rows: Sequence[Mapping[str, Any]], *, interval_minutes: int,
) -> list[IntradayBar]:
    """Aggregate source candles and exclude the newest unconfirmed bucket.

    ``rows`` must contain timezone-aware ``timestamp`` values and positive
    OHLC values. Invalid price rows are ignored as provider noise; a naive
    timestamp is a contract violation and raises so the caller cannot mark a
    bar confirmed with ambiguous Tehran/local time.
    """
    if interval_minutes <= 0:
        raise ValueError("interval must be positive")

    grouped: dict[datetime, list[tuple[datetime, float, float, float, float, int]]] = {}
    for row in rows:
        timestamp = row.get("timestamp")
        if not isinstance(timestamp, datetime):
            continue
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")

        try:
            open_price = _as_float(row.get("open"))
            high_price = _as_float(row.get("high"))
            low_price = _as_float(row.get("low"))
            close_price = _as_float(row.get("close"))
            volume = int(row.get("volume") or 0)
        except (TypeError, ValueError):
            continue
        if min(open_price, high_price, low_price, close_price) <= 0:
            continue
        if high_price < max(open_price, close_price, low_price):
            continue
        if low_price > min(open_price, close_price, high_price):
            continue

        normalized = timestamp.replace(second=0, microsecond=0)
        bucket_start = normalized - timedelta(minutes=normalized.minute % interval_minutes)
        grouped.setdefault(bucket_start, []).append(
            (timestamp, open_price, high_price, low_price, close_price, max(volume, 0))
        )

    ordered = sorted(grouped.items())
    if len(ordered) < 2:
        return []

    # The last bucket may still be forming. A following bucket is the only
    # source-level evidence available here that a prior bucket is closed.
    confirmed_groups = ordered[:-1]
    result: list[IntradayBar] = []
    for index, (bucket_start, values) in enumerate(confirmed_groups):
        values.sort(key=lambda value: value[0])
        next_bucket_first_timestamp = min(
            value[0] for value in ordered[index + 1][1]
        )
        result.append(
            IntradayBar(
                timestamp=bucket_start,
                open=values[0][1],
                high=max(value[2] for value in values),
                low=min(value[3] for value in values),
                close=values[-1][4],
                volume=sum(value[5] for value in values),
                confirmed_at=next_bucket_first_timestamp,
            )
        )
    return result

