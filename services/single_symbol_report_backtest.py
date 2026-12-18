"""Read-only, deterministic baseline for a single symbol's daily report."""
from __future__ import annotations

from datetime import date, datetime
from math import isfinite
from statistics import fmean
from typing import Any, cast

_LOOKBACK = 20
_MIN_SESSIONS = 40
_MAX_HOLD = 10
_STOP = 0.05
_TARGET = 0.10
_COST = 0.005  # Illustrative 50 bps per side, not a quoted exchange fee.
_ASSUMPTIONS: dict[str, Any] = {
    "rule": "Long on close crossing above SMA20; enter next observed open.",
    "moving_average_sessions": _LOOKBACK,
    "maximum_holding_sessions": _MAX_HOLD,
    "stop_loss_pct": 5.0,
    "take_profit_pct": 10.0,
    "cost_pct_per_side": 0.5,
    "cost_model": "Illustrative combined fee/slippage, not a quoted exchange fee.",
    "same_bar_stop_and_target": "Use stop first when OHLC cannot resolve the order.",
    "missing_data": "Reject missing/invalid OHLC; unobserved exchange sessions cannot be inferred.",
    "limitations": [
        "No verification of price adjustment, exchange-calendar completeness, liquidity, or order-queue fills.",
        "Assumes one fully invested long position at a time; no interest on cash.",
        "Historical rule illustration, not a forecast or live trade signal.",
    ],
}


def _day(value: object) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return date.fromisoformat(str(value)).isoformat()


def _price(value: object) -> float:
    if isinstance(value, bool):
        raise ValueError("boolean is not a price")
    number = float(cast(Any, value))
    if not isfinite(number) or not 1e-12 <= number <= 1e15:
        raise ValueError("price must be finite and positive")
    return number


Bar = tuple[str, float, float, float, float]


def _stop_exit(bar: Bar, entry: float) -> tuple[float, str] | None:
    _, open_, high, low, _ = bar
    stop = entry * (1 - _STOP)
    target = entry * (1 + _TARGET)
    if open_ <= stop:
        return open_, "stop_gap"
    if open_ >= target:
        return target, "target_gap_conservative"
    if low <= stop:
        return stop, "both_touched_stop_first" if high >= target else "stop"
    if high >= target:
        return target, "target"
    return None


def run_baseline_backtest(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare a fixed historical rule with no DB, mutation or live side effects."""
    result: dict[str, Any] = {
        "status": "insufficient_history",
        "sessions_supplied": len(rows),
        "minimum_sessions": _MIN_SESSIONS,
        "assumptions": dict(_ASSUMPTIONS, limitations=list(_ASSUMPTIONS["limitations"])),
    }
    bars: list[Bar] = []
    for index, row in enumerate(rows):
        try:
            day = _day(row["date"])
            open_, high, low, close = (_price(row[k]) for k in ("open", "high", "low", "close"))
            if not low <= min(open_, close) <= max(open_, close) <= high:
                raise ValueError("inconsistent OHLC")
            if bars and day <= bars[-1][0]:
                raise ValueError("dates are not strictly increasing")
        except (KeyError, TypeError, ValueError, OverflowError):
            return dict(result, status="invalid_history", invalid_row_index=index)
        bars.append((day, open_, high, low, close))
    if len(bars) < _MIN_SESSIONS:
        return result

    closes = [bar[4] for bar in bars]
    position: tuple[int, str, float] | None = None
    pending: str | None = None
    trades: list[dict[str, Any]] = []
    completed_capital = peak = 1.0
    max_closed_drawdown = 0.0
    winning_trades = 0
    for index, bar in enumerate(bars):
        day, open_, _, _, close = bar
        if pending is not None:
            position = (index, pending, open_)
            pending = None
        if position is not None:
            entry_index, signal_date, entry = position
            hit = _stop_exit(bar, entry)
            if hit is None and index - entry_index + 1 >= _MAX_HOLD:
                hit = (close, "holding_period")
            if hit is not None:
                price, reason = hit
                net = price * (1 - _COST) / (entry * (1 + _COST)) - 1
                completed_capital *= 1 + net
                winning_trades += int(net > 0)
                peak = max(peak, completed_capital)
                max_closed_drawdown = max(max_closed_drawdown, 1 - completed_capital / peak)
                trades.append({
                    "signal_date": signal_date, "entry_date": bars[entry_index][0],
                    "exit_date": day, "entry_price": entry, "exit_price": price,
                    "exit_reason": reason, "net_return_pct": round(net * 100, 4),
                })
                position = None
        if position is None and index >= _LOOKBACK:
            previous_sma = fmean(closes[index - _LOOKBACK:index])
            current_sma = fmean(closes[index - _LOOKBACK + 1:index + 1])
            if closes[index - 1] <= previous_sma and close > current_sma:
                pending = day

    benchmark_start = bars[_LOOKBACK + 1]
    benchmark = closes[-1] * (1 - _COST) / (benchmark_start[1] * (1 + _COST)) - 1
    return dict(
        result,
        status="ok" if trades else "no_closed_trades",
        history_start=bars[0][0],
        history_end=bars[-1][0],
        benchmark_start=benchmark_start[0],
        buy_and_hold_net_return_pct=round(benchmark * 100, 4),
        trades_count=len(trades),
        realized_net_return_pct=round((completed_capital - 1) * 100, 4) if trades else None,
        max_closed_trade_drawdown_pct=round(max_closed_drawdown * 100, 4) if trades else None,
        win_rate_pct=round(winning_trades / len(trades) * 100, 2)
        if trades else None,
        open_position_as_of=bars[-1][0] if position else None,
        unfilled_signal_date=pending,
        recent_trades=trades[-20:],
    )
