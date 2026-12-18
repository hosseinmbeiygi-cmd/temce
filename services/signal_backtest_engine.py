"""Signal Backtest Engine — backtests trading signals against historical market data.

Simulates entering/exiting positions based on signal directions and computes:
  - Win rate & accuracy by market/source
  - Profit factor, Sharpe ratio, max drawdown
  - Per-symbol performance breakdown
"""

from __future__ import annotations

import contextlib
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from math import isfinite
from typing import Any

from backtesting.metrics.trade_metrics import profit_factor
from core.db_utils import safe_row_str
from core.logging import get_logger
from core.result import PaginatedResult, Result
from domain.trading.iran_costs import (
    OPTION_BUY_PCT,
    OPTION_SELL_PCT,
    buy_rate,
    round_trip_rate,
    sell_rate,
)
from services.signal_accuracy_tracker import SignalAccuracyTracker

logger = get_logger(__name__)


_MARKET_SERIES = {
    # Date of stock trade, not the provider's fetch date.
    "stock": ("public.brsapi_historical_daily", "jalali_to_gregorian(date)", "price_first", "price_max", "price_min"),
    "gold": ("public.brsapi_gold_coin_history", "gregorian_date", "price_open", "price_high", "price_low"),
    "crypto": ("public.brsapi_gold_currency_pro_daily_history", "gregorian_date", "price_open", "price_high", "price_low"),
}


def _signal_anchor(signal: dict[str, Any]) -> date | None:
    """The date a signal was raised — the bar series must start *after* it.

    Without this the "future" query returns the symbol's oldest bars, so a signal
    raised today is scored against last year's price move.
    """

    market = str(signal.get("market") or "stock").casefold()
    clock_offset = timedelta(0) if market == "crypto" else timedelta(hours=3, minutes=30)
    for key in ("generated_at", "created_at", "timestamp", "time", "date", "signal_date"):
        raw = signal.get(key)
        if not raw:
            continue
        if isinstance(raw, date) and not isinstance(raw, datetime):
            return raw
        try:
            if isinstance(raw, str) and len(raw.strip()) == 10:
                return date.fromisoformat(raw.strip().replace("/", "-"))
            value = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            continue
        # The engine's naive creation timestamps are UTC. Convert before choosing the market day.
        value = value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
        return (value + clock_offset).date()
    return None



def _positive_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if isfinite(number) and 1e-12 <= number <= 1e15 else None


_DIGITS = str.maketrans("\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669\u066b\u066c", "01234567890123456789.,")
_PRICE_RE = re.compile(r"[0-9][0-9,]*(?:\.[0-9]+)?")


def _first_price(value: Any) -> float | None:
    if not isinstance(value, str):
        return _positive_number(value)
    match = _PRICE_RE.search(value.translate(_DIGITS).split("(", 1)[0].split(":")[-1])
    return _positive_number(match[0].replace(",", "")) if match else None


def _parsed_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    with contextlib.suppress(ValueError):
        return date.fromisoformat(str(value))
    return None


@dataclass(frozen=True)
class _Bar:
    day: date
    open: float
    high: float
    low: float
    close: float


def _complete_bars(rows: list[dict[str, Any]], anchor: date, *, market: str) -> list[_Bar] | None:
    if market == "stock" and any("ins_id" in row for row in rows):
        identities = {str(row.get("ins_id") or "").strip() for row in rows}
        if len(identities) != 1 or not re.fullmatch(r"[1-9][0-9]*", next(iter(identities))):
            return None
    bars: list[_Bar] = []
    previous_day = anchor
    for row in rows:
        day = _parsed_date(row.get("date"))
        open_, high, low, close = (_positive_number(row.get(key)) for key in ("open", "high", "low", "close"))
        if day is None or day <= previous_day or None in (open_, high, low, close):
            return None
        assert open_ is not None and high is not None and low is not None and close is not None
        if not low <= min(open_, close) <= max(open_, close) <= high:
            return None
        bars.append(_Bar(day, open_, high, low, close))
        previous_day = day
    return bars


def _simulate_long(
    bars: list[_Bar], stop: float | None, target: float | None,
) -> tuple[_Bar, float, str, float, float]:
    """Trade OHLC path conservatively; extrema on the exit bar are unknowable."""
    best = worst = bars[0].open
    for bar in bars:
        if stop is not None and bar.open <= stop:
            price, reason = bar.open, "stop_gap"
        elif target is not None and bar.open >= target:
            price, reason = target, "target_gap_conservative"
        elif stop is not None and bar.low <= stop:
            price = stop
            reason = "ambiguous_stop_first" if target is not None and bar.high >= target else "stop"
        elif target is not None and bar.high >= target:
            price, reason = target, "target"
        else:
            best, worst = max(best, bar.high), min(worst, bar.low)
            continue
        return bar, price, reason, max(best, price), min(worst, price)
    return bars[-1], bars[-1].close, "horizon_close", best, worst


def _limits(signal: dict[str, Any]) -> tuple[float | None, float | None] | None:
    raw_stop = signal.get("stop_loss")
    raw_target = signal.get("target1") or signal.get("take_profit")
    if not raw_target and isinstance(signal.get("targets"), str):
        raw_target = signal["targets"].split("|", 1)[0]
    stop, target = _first_price(raw_stop), _first_price(raw_target)
    if (raw_stop and stop is None) or (raw_target and target is None):
        return None
    return stop, target


def _entry_range(signal: dict[str, Any]) -> tuple[float, float] | None:
    low = signal.get("entry_low")
    high = signal.get("entry_high")
    if low is not None or high is not None:
        lower, upper = _first_price(low), _first_price(high)
    else:
        text = str(signal.get("entry_zone") or "")
        if "تا" not in text:
            return None  # A single descriptive quote is not a limit order.
        start, end = text.split("تا", 1)
        lower, upper = _first_price(start), _first_price(end)
    if lower is None or upper is None or lower > upper:
        return (0.0, 0.0)
    return lower, upper


@dataclass
class BacktestedSignal:
    """Result of backtesting a single signal against historical data."""
    signal_id: str
    symbol: str
    market: str
    source: str
    direction: str
    timeframe: str
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    return_pct: float
    correct: bool
    max_profit_pct: float
    max_loss_pct: float
    hit_target1: bool
    hit_target2: bool
    stopped_out: bool
    signal_score: float
    signal_confidence: float
    gross_return_pct: float = 0.0
    exit_reason: str = ""


@dataclass
class BacktestResult:
    """Aggregated backtest results for a set of signals."""
    total_signals: int = 0
    correct: int = 0
    accuracy_pct: float = 0.0
    total_return_pct: float = 0.0
    avg_return_pct: float = 0.0
    max_drawdown_pct: float | None = None
    profit_factor: float = 0.0
    sharpe: float | None = None
    win_rate_pct: float = 0.0
    avg_win_pct: float = 0.0
    avg_loss_pct: float = 0.0
    max_consecutive_losses: int = 0
    best_trade_pct: float = 0.0
    worst_trade_pct: float = 0.0
    by_market: dict[str, dict[str, Any]] = field(default_factory=dict)
    by_source: dict[str, dict[str, Any]] = field(default_factory=dict)
    trades: list[dict[str, Any]] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_signals": self.total_signals,
            "correct": self.correct,
            "accuracy_pct": round(self.accuracy_pct, 2),
            "total_return_pct": round(self.total_return_pct, 2),
            "avg_return_pct": round(self.avg_return_pct, 2),
            "max_drawdown_pct": self.max_drawdown_pct,
            "profit_factor": round(self.profit_factor, 2),
            "sharpe": self.sharpe,
            "win_rate_pct": round(self.win_rate_pct, 2),
            "avg_win_pct": round(self.avg_win_pct, 2),
            "avg_loss_pct": round(self.avg_loss_pct, 2),
            "max_consecutive_losses": self.max_consecutive_losses,
            "best_trade_pct": round(self.best_trade_pct, 2),
            "worst_trade_pct": round(self.worst_trade_pct, 2),
            "by_market": self.by_market,
            "by_source": self.by_source,
            "skipped": self.skipped,
            "trades": self.trades,
            "total_return_basis": "sum_of_overlapping_signal_returns_not_portfolio",
            "portfolio_metrics_note": "No capital allocation/equity curve: Sharpe and drawdown unavailable.",
            "execution_note": "OHLC model only: open/limit fill, slippage, corporate-action, and exchange-calendar completeness are not verified. Non-stock fees are illustrative.",
        }


class SignalBacktestEngine:
    """Evaluate independent long-entry signals, not a portfolio equity curve."""

    TSE_ROUND_TRIP_COST_PCT = round_trip_rate("tse_equity")

    DEFAULT_TRANSACTION_COSTS = {
        "stock": TSE_ROUND_TRIP_COST_PCT,
        "gold": 0.005,  # Illustrative estimate; spot coin tables are not TSE trades.
        "currency": TSE_ROUND_TRIP_COST_PCT,
        "commodity": TSE_ROUND_TRIP_COST_PCT,
        "ime": TSE_ROUND_TRIP_COST_PCT,
        "option": OPTION_BUY_PCT + OPTION_SELL_PCT,
        "crypto": 0.005,
    }

    def __init__(self, session: Any = None) -> None:
        self._session = session
        self._tracker = SignalAccuracyTracker(session=session)

    async def backtest_signals(
        self,
        signals: list[dict[str, Any]],
        days_forward: int = 30,
        market: str | None = None,
        source: str | None = None,
        cancel_check: Callable[[], Awaitable[bool]] | None = None,
    ) -> Result[BacktestResult]:
        """Backtest a list of signals against actual price movement.

        For each signal, fetches future price data (up to days_forward days)
        and evaluates whether the signal direction was correct.
        """
        try:
            if not isinstance(days_forward, int) or isinstance(days_forward, bool) or not 1 <= days_forward <= 252:
                return Result.fail("days_forward must be 1 to 252 observed sessions")

            from core.database import async_session_factory

            if async_session_factory is None:
                return Result.fail("No database session available")

            async with async_session_factory() as session:
                outcomes: list[BacktestedSignal] = []
                skipped: Counter[str] = Counter()

                for signal in signals:
                    if cancel_check is not None and await cancel_check():
                        from services.signal_insights_execution import SignalInsightsCancelled

                        raise SignalInsightsCancelled()
                    symbol = str(signal.get("symbol") or "").strip()
                    market_type = str(signal.get("market") or "stock").casefold()
                    direction = str(signal.get("direction") or "").casefold()
                    timeframe = str(signal.get("timeframe") or "daily").casefold()
                    anchor = _signal_anchor(signal)
                    if (market and market_type != market) or (source and signal.get("source") != source):
                        skipped["filtered"] += 1
                        continue
                    if not symbol or anchor is None:
                        skipped["missing_signal_identity_or_date"] += 1
                        continue
                    if direction != "buy":
                        skipped["not_a_long_entry"] += 1
                        continue
                    if timeframe not in {"daily", "day", "1d"}:
                        skipped["unsupported_timeframe"] += 1
                        continue
                    if market_type not in _MARKET_SERIES:
                        skipped["unsupported_market_history"] += 1
                        continue
                    if signal.get("execution_status") not in {None, "tradable"}:
                        skipped["signal_not_tradable"] += 1
                        continue

                    hist_data = await self._fetch_future_prices(
                        session, symbol, market_type, 0.0, days_forward, from_date=anchor,
                    )
                    if len(hist_data) < days_forward:
                        skipped["incomplete_horizon"] += 1
                        continue
                    bars = _complete_bars(hist_data, anchor, market=market_type)
                    if not bars:
                        skipped["invalid_or_duplicate_bars"] += 1
                        continue
                    limits = _limits(signal)
                    if limits is None:
                        skipped["invalid_exit_levels"] += 1
                        continue
                    stop, target = limits
                    entry = bars[0].open
                    bounds = _entry_range(signal)
                    if bounds is not None and not bounds[0] <= entry <= bounds[1]:
                        skipped["entry_outside_signal_range"] += 1
                        continue
                    # A bracket that is already breached at the new open isn't a filled entry.
                    if (stop is not None and entry <= stop) or (target is not None and entry >= target):
                        skipped["entry_outside_exit_bracket"] += 1
                        continue
                    exit_bar, exit_price, reason, best, worst = _simulate_long(bars, stop, target)
                    profile = signal.get("session_profile") or "tse_equity"
                    if market_type == "stock":
                        try:
                            entry_fee, exit_fee = buy_rate(profile), sell_rate(profile)
                        except (TypeError, ValueError):
                            skipped["unknown_fee_schedule"] += 1
                            continue
                    else:
                        entry_fee = exit_fee = self.DEFAULT_TRANSACTION_COSTS[market_type] / 2
                    net = (exit_price * (1 - exit_fee) / (entry * (1 + entry_fee)) - 1) * 100
                    outcomes.append(BacktestedSignal(
                        signal_id=str(signal.get("id") or ""),
                        symbol=symbol,
                        market=market_type,
                        source=str(signal.get("source") or "unknown"),
                        direction=direction,
                        timeframe=timeframe,
                        entry_date=bars[0].day.isoformat(),
                        exit_date=exit_bar.day.isoformat(),
                        entry_price=entry,
                        exit_price=exit_price,
                        return_pct=net,
                        correct=exit_price > entry,
                        max_profit_pct=(best / entry - 1) * 100,
                        max_loss_pct=(1 - worst / entry) * 100,
                        hit_target1=reason in {"target", "target_gap_conservative"},
                        hit_target2=False,  # This model exits the full position at the first target.
                        stopped_out=reason in {"stop", "stop_gap", "ambiguous_stop_first"},
                        signal_score=_positive_number(signal.get("strength")) or 0.0,
                        signal_confidence=_positive_number(signal.get("confidence")) or 0.0,
                        gross_return_pct=(exit_price / entry - 1) * 100,
                        exit_reason=reason,
                    ))

                result = self._aggregate_results(outcomes)
                result.skipped = dict(skipped)
                return Result.ok(result)

        except Exception as e:
            from services.signal_insights_execution import SignalInsightsCancelled

            if isinstance(e, SignalInsightsCancelled):
                raise
            logger.error("Signal backtest failed: %s", e, exc_info=True)
            return Result.fail(str(e))

    async def _fetch_future_prices(
        self,
        session: Any,
        symbol: str,
        market: str,
        current_price: float,
        days_forward: int,
        from_date: date | None = None,
    ) -> list[dict[str, Any]]:
        """Read source OHLC only; do not hide data-source errors or invent bars."""
        from core.database import text

        market_series = _MARKET_SERIES.get(market)
        if market_series is None or from_date is None:
            return []
        table, day, open_col, high_col, low_col = market_series
        result = await session.execute(text(f"""
            SELECT {day}, {open_col} AS open, {high_col} AS high,
                   {low_col} AS low, price_close AS close, ins_id
            FROM {table}
            WHERE symbol = :symbol AND {day} > :from_date AND {day} < :as_of
            ORDER BY {day} ASC
            LIMIT :days
        """), {"symbol": symbol, "from_date": from_date, "days": days_forward + 1,
               "as_of": _signal_anchor({"generated_at": datetime.now(UTC), "market": market})})
        rows = result.fetchall()
        # If the sentinel duplicates the last horizon day, retain it so validation
        # rejects the ambiguous series instead of choosing an arbitrary final price.
        if len(rows) > days_forward and rows[days_forward][0] != rows[days_forward - 1][0]:
            rows = rows[:days_forward]
        return [
            {"date": safe_row_str(row, idx=0), "open": row[1],
             "high": row[2], "low": row[3], "close": row[4],
             **({"ins_id": row[5]} if len(row) > 5 else {})}
            for row in rows
        ]

    def _aggregate_results(self, outcomes: list[BacktestedSignal]) -> BacktestResult:
        """Aggregate individual backtest results into summary statistics."""
        if not outcomes:
            return BacktestResult()

        result = BacktestResult(
            total_signals=len(outcomes),
            trades=[{
                "symbol": o.symbol, "market": o.market, "source": o.source,
                "direction": o.direction, "return_pct": round(o.return_pct, 2),
                "correct": o.correct, "entry_price": o.entry_price,
                "exit_price": o.exit_price,
                "max_profit_pct": round(o.max_profit_pct, 2),
                "max_loss_pct": round(o.max_loss_pct, 2),
                "entry_date": o.entry_date, "exit_date": o.exit_date,
                "exit_reason": o.exit_reason, "gross_return_pct": round(o.gross_return_pct, 2),
                "hit_target1": o.hit_target1, "hit_target2": o.hit_target2,
                "stopped_out": o.stopped_out,
            } for o in outcomes],
        )

        # Accuracy
        result.correct = sum(1 for o in outcomes if o.correct)
        result.accuracy_pct = (result.correct / max(result.total_signals, 1)) * 100

        # Returns
        returns = [o.return_pct for o in outcomes]
        result.total_return_pct = sum(returns)
        result.avg_return_pct = sum(returns) / max(len(returns), 1)

        # Win/Loss stats
        wins = [r for r in returns if r > 0]
        losses = [r for r in returns if r <= 0]
        result.win_rate_pct = (len(wins) / max(len(returns), 1)) * 100
        result.avg_win_pct = sum(wins) / max(len(wins), 1) if wins else 0
        result.avg_loss_pct = sum(losses) / max(len(losses), 1) if losses else 0

        # Best/Worst
        result.best_trade_pct = max(returns) if returns else 0
        result.worst_trade_pct = min(returns) if returns else 0

        # Max consecutive losses
        max_consec = 0
        current_consec = 0
        for o in sorted(outcomes, key=lambda trade: (trade.exit_date, trade.entry_date)):
            if o.return_pct <= 0:
                current_consec += 1
                max_consec = max(max_consec, current_consec)
            else:
                current_consec = 0
        result.max_consecutive_losses = max_consec

        # Profit factor — one shared definition with AnalyticsEngine (D-04):
        # never ``inf``, which serialises as invalid JSON.
        result.profit_factor = profit_factor(wins, losses)

        # Irregular, overlapping trades do not define a daily portfolio equity curve.
        # Do not publish annualized Sharpe or drawdown without the necessary model.

        # By market
        markets = {o.market for o in outcomes}
        for m in markets:
            m_outcomes = [o for o in outcomes if o.market == m]
            m_correct = sum(1 for o in m_outcomes if o.correct)
            result.by_market[m] = {
                "total": len(m_outcomes),
                "correct": m_correct,
                "accuracy_pct": round((m_correct / max(len(m_outcomes), 1)) * 100, 2),
                "avg_return_pct": round(sum(o.return_pct for o in m_outcomes) / max(len(m_outcomes), 1), 2),
            }

        # By source
        sources = {o.source for o in outcomes}
        for s in sources:
            s_outcomes = [o for o in outcomes if o.source == s]
            s_correct = sum(1 for o in s_outcomes if o.correct)
            result.by_source[s] = {
                "total": len(s_outcomes),
                "correct": s_correct,
                "accuracy_pct": round((s_correct / max(len(s_outcomes), 1)) * 100, 2),
            }

        return result

    async def get_backtest_history(
        self,
        market: str | None = None,
        source: str | None = None,
        days: int = 90,
        page: int = 1,
        page_size: int = 50,
    ) -> Result[PaginatedResult[dict[str, Any]]]:
        """Do not label live signal-tracking results as simulation history."""
        return Result.fail("Backtest history is not persisted by this engine")
