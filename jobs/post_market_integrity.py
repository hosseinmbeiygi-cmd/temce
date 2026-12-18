"""Read-only post-market integrity checks for Tehran-market time series.

The checker deliberately reports anomalies instead of repairing rows.  A repair
needs source provenance, corporate-action policy, and an explicit operator
decision; silently rewriting market history would make later backtests
irreproducible.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy import text

from core.time.market_dates import parse_market_date
from services.data_layer import MAX_JUMP


@dataclass(frozen=True)
class IntegrityIssue:
    code: str
    symbol: str
    key: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class IntegrityReport:
    source: str
    checked: int
    valid: int
    counts: dict[str, int]
    issues: list[IntegrityIssue]
    gap_ranges: list[dict[str, Any]]

    @property
    def ok(self) -> bool:
        return not self.issues and not self.counts and self.checked == self.valid

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "checked": self.checked,
            "valid": self.valid,
            "ok": self.ok,
            "counts": dict(self.counts),
            "issues": [
                {
                    "code": issue.code,
                    "symbol": issue.symbol,
                    "key": issue.key,
                    "details": issue.details,
                }
                for issue in self.issues
            ],
            "gap_ranges": list(self.gap_ranges),
        }


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        raw = value.strip()[:10].replace("/", "-")
        try:
            return date.fromisoformat(raw)
        except ValueError:
            return None
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _row_key(row: Mapping[str, Any]) -> tuple[str, date | str | None]:
    symbol = str(row.get("symbol") or row.get("l18") or "").strip()
    parsed = _as_date(row.get("gregorian_date")) or _as_date(row.get("date"))
    return symbol, parsed or str(row.get("date") or "").strip() or None


def audit_market_records(
    rows: Iterable[Mapping[str, Any]],
    *,
    market: str = "stock",
    max_gap_days: int = 7,
    source: str = "market_records",
) -> IntegrityReport:
    """Audit daily OHLCV-like mappings without mutating the input or database.

    ``max_gap_days`` is intentionally conservative: the default does not call
    ordinary Tehran weekends/holidays a missing candle.  A stricter calendar
    can be supplied by a later, verified market-calendar integration.
    """

    materialized = list(rows)
    issues: list[IntegrityIssue] = []
    counts: Counter[str] = Counter()
    seen: set[tuple[str, date | str | None]] = set()
    by_symbol: defaultdict[str, list[tuple[date, Mapping[str, Any]]]] = defaultdict(list)
    row_issue_counts: Counter[int] = Counter()

    def add(code: str, symbol: str, key: str | None, details: dict[str, Any], row_index: int | None = None) -> None:
        issues.append(IntegrityIssue(code=code, symbol=symbol, key=key, details=details))
        counts[code] += 1
        if row_index is not None:
            row_issue_counts[row_index] += 1

    for index, row in enumerate(materialized):
        symbol, key_value = _row_key(row)
        key = str(key_value) if key_value is not None else None
        if not symbol:
            add("missing_symbol", symbol, key, {}, index)

        if (symbol, key_value) in seen:
            add("duplicate", symbol, key, {}, index)
        else:
            seen.add((symbol, key_value))

        current_date = _as_date(row.get("gregorian_date")) or _as_date(row.get("date"))
        if current_date is None:
            add("invalid_date", symbol, key, {}, index)
        else:
            by_symbol[symbol].append((current_date, row))

        prices = {name: _number(row.get(name)) for name in ("open", "high", "low", "close")}
        missing_prices = [name for name, price in prices.items() if price is None]
        if missing_prices:
            add("missing_ohlc", symbol, key, {"fields": missing_prices}, index)
        for name, price in prices.items():
            if price is not None and price <= 0:
                add("non_positive_price", symbol, key, {"field": name, "value": price}, index)

        volume = _number(row.get("volume"))
        if volume is not None and volume < 0:
            add("negative_volume", symbol, key, {"value": volume}, index)

        if all(prices[name] is not None for name in prices):
            open_price = prices["open"]
            high_price = prices["high"]
            low_price = prices["low"]
            close_price = prices["close"]
            assert open_price is not None and high_price is not None
            assert low_price is not None and close_price is not None
            if high_price < max(open_price, close_price) or low_price > min(open_price, close_price) or high_price < low_price:
                add("ohlc_order", symbol, key, {}, index)

        previous_close = _number(row.get("previous_close"))
        reference_price = prices["close"] if prices["close"] and prices["close"] > 0 else prices["open"]
        if reference_price is not None and previous_close is not None and previous_close > 0:
            has_corporate_action = bool(row.get("has_corporate_action"))
            allowed = MAX_JUMP.get(market, MAX_JUMP["stock"])
            if not has_corporate_action and abs(reference_price - previous_close) / previous_close > allowed:
                add(
                    "price_jump",
                    symbol,
                    key,
                    {"previous_close": previous_close, "price": reference_price, "allowed_ratio": allowed},
                    index,
                )

    gap_ranges: list[dict[str, Any]] = []
    if max_gap_days >= 0:
        for symbol, dated_rows in by_symbol.items():
            ordered = sorted(dated_rows, key=lambda item: item[0])
            for (previous_date, _), (current_date, _) in zip(ordered, ordered[1:], strict=False):
                distance = (current_date - previous_date).days
                if distance > max_gap_days:
                    gap = {
                        "symbol": symbol,
                        "start": previous_date.isoformat(),
                        "end": current_date.isoformat(),
                        "missing_days": distance - 1,
                    }
                    gap_ranges.append(gap)
                    add("missing_date", symbol, current_date.isoformat(), gap)

    valid = sum(1 for index in range(len(materialized)) if row_issue_counts[index] == 0)
    return IntegrityReport(
        source=source,
        checked=len(materialized),
        valid=valid,
        counts=dict(counts),
        issues=issues,
        gap_ranges=gap_ranges,
    )


async def audit_historical_daily(session: Any, *, max_gap_days: int = 7) -> IntegrityReport:
    """Run the audit against the daily BrsApi table using a read-only query."""

    result = await session.execute(text(
        """
        SELECT symbol, date, gregorian_date,
               price_first AS open,
               price_max AS high,
               price_min AS low,
               price_close AS close,
               trade_volume AS volume,
               price_yesterday AS previous_close
          FROM brsapi_historical_daily
         ORDER BY symbol, gregorian_date NULLS LAST, date
        """
    ))
    def trade_date_rows() -> Iterable[Mapping[str, Any]]:
        for ordinal, row in enumerate(result.mappings().all(), start=1):
            # In this table gregorian_date is a legacy fetch stamp (see 0109).
            # An invalid source date cannot be rescued by a valid fetch stamp.
            try:
                parsed = parse_market_date(row.get("date"))
            except ValueError:
                parsed = None
            yield {
                **row,
                "gregorian_date": parsed.gregorian_date if parsed else None,
                # Give undated rows distinct, bounded keys without logging the
                # source text, so they are invalid dates, not false duplicates.
                "date": None if parsed else f"unverified-date:{ordinal}",
            }

    return audit_market_records(
        trade_date_rows(),
        market="stock",
        max_gap_days=max_gap_days,
        source="brsapi_historical_daily",
    )


__all__ = ["IntegrityIssue", "IntegrityReport", "audit_historical_daily", "audit_market_records"]
