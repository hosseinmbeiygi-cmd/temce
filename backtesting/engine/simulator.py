"""BacktestSimulator — unified deterministic core for bar-based and event-based backtesting.

Key design decisions (from architecture review):
1. Core execution loop is SYNCHRONOUS (deterministic, reproducible)
2. Only orchestration layer (parallel runs) uses async
3. Shared Portfolio/Broker for both bar-based and event-based paths
4. Sequence IDs on events guarantee deterministic ordering
5. Incremental indicators prevent look-ahead bias
6. Run Manifest captures full reproducibility metadata
"""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime
from threading import Event
from typing import Any

from backtesting.costs.iran_costs import IranTransactionCosts
from backtesting.engine.broker import Broker
from backtesting.engine.portfolio import PortfolioManager
from backtesting.strategies.base import BaseStrategy
from backtesting.types import BacktestResult, EquityPoint, FillEvent, OrderEvent
from core.logging import get_logger
from core.result import Result
from core.time import now_tehran
from domain.common.enum_types import OrderSide, OrderType

logger = get_logger(__name__)


def _timestamp_order(order: Any, timestamp: Any) -> Any:
    if timestamp is None:
        return order
    return replace(order, timestamp=timestamp)


def _positive_price(value: Any) -> float | None:
    try:
        price = float(value)
        return price if math.isfinite(price) and price > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _execution_allowed(bar: dict[str, Any]) -> bool:
    # Missing key preserves the explicit legacy contract for direct callers;
    # an explicitly unknown state or any market restriction is not a fill.
    if bar.get("is_halted") or bar.get("is_suspended"):
        return False
    return "execution_status" not in bar or bar["execution_status"] == "tradable"


def _bar_time(value: Any) -> datetime | None:
    from backtesting.clock import to_utc

    if isinstance(value, datetime):
        return to_utc(value)
    if isinstance(value, str):
        try:
            return to_utc(datetime.fromisoformat(value))
        except ValueError:
            return None
    return None


class BacktestSimulator:
    """Unified deterministic backtesting simulator.

    Both bar-based and event-based strategies share this core.
    The execution loop is synchronous to guarantee determinism.
    """

    def __init__(
        self,
        broker: Broker | None = None,
        portfolio: PortfolioManager | None = None,
        commission_pct: float | None = None,
        slippage_bps: float | None = None,
        execution_timing: str | None = None,
    ) -> None:
        if broker is not None:
            self.broker = broker
        else:
            # BT-01: load cost rates from config/backtest_costs.yaml so that
            # changes to the YAML actually affect execution.  from_config() was
            # implemented but had zero callers — commission_pct/slippage_bps
            # overrides from the caller still take precedence.
            _costs = IranTransactionCosts.from_config()
            kwargs: dict = {"cost_model": _costs}
            if commission_pct is not None:
                kwargs["commission_pct"] = commission_pct
            if slippage_bps is not None:
                kwargs["slippage_bps"] = slippage_bps
            self.broker = Broker(**kwargs)
        self.portfolio = portfolio or PortfolioManager()
        # Execution timing: "next_open" (default, realistic — signal on bar t
        # fills at bar t+1's open) or "same_close" (legacy: fill at bar t's
        # close, only valid with shift(1) features). From config when None.
        self.execution_timing = execution_timing or self._default_timing()

    @staticmethod
    def _default_timing() -> str:
        try:
            import yaml  # type: ignore

            with open("config/backtest_costs.yaml", encoding="utf-8") as f:
                return str((yaml.safe_load(f) or {}).get("execution_timing", "next_open"))
        except Exception:
            return "next_open"

    def _create_lightweight_context(self, strategy: BaseStrategy) -> Any:
        """Create a lightweight context for strategies that need capital/position info."""
        from backtesting.engine.clock import Clock
        from backtesting.market.market_engine import MarketEngine
        from backtesting.orders.manager import OrderManager
        from backtesting.strategies.context import StrategyContext

        ctx = StrategyContext(
            market_engine=MarketEngine(),
            portfolio=self.portfolio,
            order_api=OrderManager(),
            clock=Clock(),
        )
        return ctx

    def run(
        self,
        strategy: BaseStrategy,
        initial_capital: float = 1_000_000_000,
        data: list[dict[str, Any]] | None = None,
        cancel_flag: bool = False,
        cancel_event: Event | None = None,
    ) -> Result[BacktestResult]:
        """Run backtest synchronously (deterministic).

        This is the core execution method. It is intentionally synchronous
        to guarantee that:
        - Event ordering is deterministic
        - Results are reproducible with the same seed
        - No race conditions from async scheduling

        For parallel execution of multiple backtests, use run_parallel().
        """
        try:
            self.portfolio.reset(initial_capital)
            strategy.reset()

            # Wire context into strategy for position sizing
            ctx = self._create_lightweight_context(strategy)
            strategy.set_context(ctx)

            equity_curve: list[EquityPoint] = []
            all_fills: list[FillEvent] = []
            sequence_id = 0

            bars = data or []
            close_only_input = bool(bars) and not any(
                "open" in bar or "execution_status" in bar for bar in bars
            )
            pending: dict[str, tuple[datetime | None, list[OrderEvent]]] = {}
            waiting_bars = 0
            previous_time: datetime | None = None
            instrument_times: dict[str, datetime] = {}

            for bar in bars:
                cancelled = cancel_flag or (cancel_event is not None and cancel_event.is_set())
                if cancelled:
                    logger.info("Backtest cancelled at bar %d/%d", len(equity_curve), len(bars))
                    break

                instrument_id = bar.get("instrument_id", "")
                close_price = _positive_price(bar.get("close"))
                execution_allowed = _execution_allowed(bar)
                timestamp = bar.get("timestamp")
                bar_time = _bar_time(timestamp)
                if "execution_status" in bar and bar_time is None:
                    raise ValueError("a dated execution-status bar requires a valid timestamp")
                if bar_time is not None:
                    last_instrument_time = instrument_times.get(instrument_id)
                    if previous_time is not None and bar_time < previous_time:
                        raise ValueError("backtest bars must be in chronological order")
                    if instrument_id and last_instrument_time == bar_time:
                        raise ValueError(f"duplicate backtest bar for {instrument_id}")
                    previous_time = instrument_times[instrument_id] = bar_time
                    ctx.clock.jump_to(bar_time)

                if self.execution_timing == "next_open":
                    # The execution step precedes exposing this bar's close to
                    # the strategy. Other instruments and non-fillable bars
                    # cannot consume the pending entry/exit.
                    fill_price = close_price if close_only_input else _positive_price(bar.get("open"))
                    batch = pending.get(instrument_id)
                    if batch is not None:
                        signal_time, _ = batch
                        after_signal = bar_time is None or signal_time is None or bar_time > signal_time
                        if execution_allowed and fill_price is not None and after_signal:
                            for order in pending.pop(instrument_id)[1]:
                                fill = self.broker.submit_order_sync(
                                    _timestamp_order(replace(order, price=fill_price), timestamp)
                                )
                                if fill and self.portfolio.update_fill_sync(fill):
                                    all_fills.append(fill)
                        else:
                            waiting_bars += 1

                # Mark-to-market using bar close price
                if instrument_id and close_price is not None:
                    self.portfolio.mark_to_market_sync({instrument_id: close_price})
                elif "prices" in bar:
                    self.portfolio.mark_to_market_sync(bar["prices"])

                # The close callback now sees executed opens and this
                # close's portfolio valuation, not the pre-open inventory.
                orders = list(strategy.on_bar(bar))
                stop_loss = getattr(self, "_stop_loss", None)
                take_profit = getattr(self, "_take_profit", None)
                if instrument_id and close_price is not None and (stop_loss or take_profit):
                    position = self.portfolio.get_position_states().get(instrument_id)
                    if position and position.quantity > 0:
                        stopped = stop_loss and stop_loss.should_stop_out(position, close_price)
                        targeted = take_profit and take_profit.should_take_profit(
                            position, close_price
                        )
                        if stopped or targeted:
                            risk_order = OrderEvent(
                                instrument_id=instrument_id,
                                side=OrderSide.SELL,
                                quantity=position.quantity,
                                price=float(close_price),
                                order_type=OrderType.MARKET,
                                timestamp=timestamp or now_tehran(),
                                daily_volume=int(bar.get("volume") or 0) or None,
                            )
                            # A close-confirmed stop/target is a market exit
                            # intent, not an imaginary fill at that same close.
                            orders = [order for order in orders if order.instrument_id != instrument_id]
                            if self.execution_timing == "next_open":
                                pending[instrument_id] = (bar_time, [risk_order])
                            else:
                                orders.insert(0, risk_order)

                if self.execution_timing == "next_open":
                    batches: dict[str, list[OrderEvent]] = {}
                    for order in orders:
                        batches.setdefault(order.instrument_id, []).append(order)
                    for target, batch in batches.items():
                        pending.setdefault(target, (bar_time, batch))
                elif execution_allowed:
                    # Legacy same-close approximation, not the default.
                    for order in orders:
                        order = _timestamp_order(order, timestamp)
                        fill = self.broker.submit_order_sync(order)
                        if fill and self.portfolio.update_fill_sync(fill):
                            all_fills.append(fill)
                    if orders and instrument_id and close_price is not None:
                        self.portfolio.mark_to_market_sync({instrument_id: close_price})

                equity_curve.append(
                    EquityPoint(
                        timestamp=bar.get("timestamp", now_tehran()),
                        nav=self.portfolio.get_nav(),
                        cash=self.portfolio.get_cash(),
                        positions_value=self.portfolio.get_positions_value(),
                    )
                )

                sequence_id += 1

            result = BacktestResult(
                strategy_name=strategy.__class__.__name__,
                initial_capital=initial_capital,
                final_capital=self.portfolio.get_nav(),
                total_return=self.portfolio.get_nav() - initial_capital,
                total_return_pct=((self.portfolio.get_nav() / initial_capital) - 1) * 100,
                total_trades=len(all_fills),
                equity_curve=equity_curve,
                trades=all_fills,
                metadata={
                    "cancelled": bool(cancel_flag or (cancel_event is not None and cancel_event.is_set())),
                    "total_bars": len(bars),
                    "sequence_id_max": sequence_id,
                    "execution_timing": self.execution_timing,
                    "dropped_last_bar_signals": sum(len(batch) for _, batch in pending.values()),
                    "non_fillable_pending_bars": waiting_bars,
                    "close_only_execution_fallback": close_only_input,
                },
            )
            return Result.ok(result)
        except Exception as e:
            logger.error("Backtest failed: %s", e)
            return Result.fail(str(e))

    # Keep async wrapper for API compatibility (orchestration layer only)
    async def run_async(
        self,
        strategy: BaseStrategy,
        initial_capital: float = 1_000_000_000,
        data: list[dict[str, Any]] | None = None,
    ) -> Result[BacktestResult]:
        """Offload the synchronous core loop to a worker thread.

        The simulation is CPU-bound and can run for seconds; awaiting it
        directly would block the event loop and stall every other request.
        """
        import asyncio

        return await asyncio.to_thread(self.run, strategy, initial_capital, data)

    @staticmethod
    async def run_parallel(
        tasks: list[tuple[BaseStrategy, float, list[dict[str, Any]]]],
        max_concurrent: int = 10,
    ) -> list[Result[BacktestResult]]:
        """Run multiple backtests in parallel (for Grid Search / Monte Carlo).

        Each backtest runs in its own simulator instance for isolation.
        The async is used here ONLY for I/O-bound parallelism between runs,
        NOT within a single run's core loop.
        """
        import asyncio

        semaphore = asyncio.Semaphore(max_concurrent)

        async def _run_one(strategy, capital, data):
            async with semaphore:
                sim = BacktestSimulator()
                return sim.run(strategy, capital, data)

        tasks_coros = [_run_one(s, c, d) for s, c, d in tasks]
        return await asyncio.gather(*tasks_coros)
