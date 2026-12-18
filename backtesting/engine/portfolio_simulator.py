from __future__ import annotations

import asyncio
import copy
import dataclasses
from typing import Any

from backtesting.engine.broker import Broker
from backtesting.engine.portfolio import PortfolioManager
from backtesting.engine.simulator import _execution_allowed, _positive_price
from backtesting.portfolio.allocator import Allocator
from backtesting.portfolio.rebalancer import Rebalancer
from backtesting.strategies.base import BaseStrategy
from backtesting.types import BacktestResult, EquityPoint, FillEvent, OrderEvent
from core.logging import get_logger
from core.result import Result
from core.time import now_tehran
from domain.common.enum_types import OrderSide, OrderType

logger = get_logger(__name__)


class PortfolioBacktestSimulator:
    """Multi-instrument portfolio backtest simulator.

    Runs a strategy across multiple instruments simultaneously,
    allocates capital, and optionally rebalances.
    """

    def __init__(
        self,
        broker: Broker | None = None,
        portfolio: PortfolioManager | None = None,
        allocator: Allocator | None = None,
        rebalancer: Rebalancer | None = None,
        commission_pct: float | None = None,
        slippage_bps: float | None = None,
    ) -> None:
        if broker is not None:
            self.broker = broker
        else:
            kwargs = {}
            if commission_pct is not None:
                kwargs["commission_pct"] = commission_pct
            if slippage_bps is not None:
                kwargs["slippage_bps"] = slippage_bps
            self.broker = Broker(**kwargs)
        self.portfolio = portfolio or PortfolioManager()
        self.allocator = allocator or Allocator(method="equal")
        self.rebalancer = rebalancer

    @staticmethod
    def _cap_buy_to_allocation(
        order: OrderEvent,
        available_cash: float,
    ) -> OrderEvent | None:
        if order.side != OrderSide.BUY:
            return order
        if available_cash <= 0 or order.price <= 0:
            return None
        quantity = min(order.quantity, int(available_cash / order.price))
        if quantity <= 0:
            return None
        return dataclasses.replace(order, quantity=quantity)

    async def _fill_within_allocation(self, order: OrderEvent, available_cash: float) -> FillEvent | None:
        proposed = await self.broker.submit_order(order)
        if proposed is None or order.side != OrderSide.BUY:
            return proposed
        if proposed.price * proposed.quantity + proposed.commission <= available_cash:
            return proposed

        # A notional-only cap can overspend an instrument's allocated sleeve
        # even when the shared portfolio still has cash. Requote the largest
        # whole quantity that fits actual execution price, impact and fees.
        low, high, best = 1, proposed.quantity - 1, None
        while low <= high:
            quantity = (low + high) // 2
            candidate = self.broker.submit_order_sync(dataclasses.replace(order, quantity=quantity))
            if candidate is None or candidate.price * candidate.quantity + candidate.commission > available_cash:
                high = quantity - 1
            else:
                best = candidate
                low = quantity + 1
        return best

    async def run(
        self,
        strategy: BaseStrategy,
        initial_capital: float,
        data_by_instrument: dict[str, list[dict[str, Any]]],
        cancel_event: asyncio.Event | None = None,
        target_weights: dict[str, float] | None = None,
    ) -> Result[BacktestResult]:
        """Run portfolio backtest across multiple instruments.

        Args:
            strategy: Strategy instance to generate signals
            initial_capital: Starting capital
            data_by_instrument: {instrument_id: [bar_dict, ...]} - aligned by timestamp
            cancel_event: Optional cancellation event
            target_weights: Target allocation weights (for rebalancing)
        """
        try:
            self.portfolio.reset(initial_capital)
            instruments = list(data_by_instrument.keys())
            if not instruments:
                return Result.fail("No instrument data provided")

            # Allocate initial capital
            weights = target_weights or {inst: 1.0 / len(instruments) for inst in instruments}
            allocations = self.allocator.allocate(
                initial_capital,
                instruments,
                [weights.get(i, 0) for i in instruments],
            )
            allocation_remaining = dict(allocations)

            # Each instrument owns an independent strategy state. Reusing one
            # MA/RSI instance mixes histories and makes every order inherit the
            # first instrument's identifier.
            strategies: dict[str, BaseStrategy] = {}
            for inst in instruments:
                local_strategy = copy.deepcopy(strategy)
                local_strategy.reset()
                if hasattr(local_strategy, "instrument_id"):
                    local_strategy.instrument_id = inst
                strategies[inst] = local_strategy

            # Align timestamps across instruments
            all_timestamps: set[str] = set()
            for bars in data_by_instrument.values():
                for bar in bars:
                    ts = bar.get("timestamp", "")
                    if ts:
                        all_timestamps.add(ts)
            sorted_timestamps = sorted(all_timestamps)

            # Build lookup: instrument_id -> {timestamp: bar}
            bar_lookup: dict[str, dict[str, dict[str, Any]]] = {}
            for inst, bars in data_by_instrument.items():
                bar_lookup[inst] = {}
                for bar in bars:
                    stamp = bar.get("timestamp")
                    if not stamp:
                        continue
                    if stamp in bar_lookup[inst]:
                        raise ValueError(f"duplicate backtest bar for {inst}")
                    bar_lookup[inst][stamp] = bar

            equity_curve: list[EquityPoint] = []
            all_fills: list[FillEvent] = []
            pending: dict[str, list[OrderEvent]] = {inst: [] for inst in instruments}

            for ts in sorted_timestamps:
                if cancel_event is not None and cancel_event.is_set():
                    break

                current_prices: dict[str, float] = {}
                current_bars: dict[str, dict[str, Any]] = {}
                for inst in instruments:
                    bar = bar_lookup[inst].get(ts)
                    if bar is None:
                        continue
                    current_bars[inst] = bar
                    close_price = _positive_price(bar.get("close"))
                    if close_price is not None:
                        current_prices[inst] = close_price

                    # Signals from the previous bar execute at this bar's open.
                    open_price = _positive_price(bar.get("open"))
                    if open_price is not None and _execution_allowed(bar):
                        for order in pending[inst]:
                            if order.instrument_id not in ("", inst):
                                raise ValueError(
                                    f"strategy order instrument {order.instrument_id!r} "
                                    f"does not match {inst!r}"
                                )
                            executable = dataclasses.replace(
                                order,
                                instrument_id=inst,
                                price=open_price,
                                timestamp=bar.get("timestamp", order.timestamp),
                            )
                            executable = self._cap_buy_to_allocation(
                                executable, allocation_remaining[inst]
                            )
                            if executable is None:
                                continue
                            fill = await self._fill_within_allocation(executable, allocation_remaining[inst])
                            if fill and await self.portfolio.update_fill(fill):
                                allocation_remaining[inst] += (
                                    -fill.price * fill.quantity - fill.commission
                                    if fill.side == OrderSide.BUY
                                    else fill.price * fill.quantity - fill.commission
                                )
                                all_fills.append(fill)
                        pending[inst] = []

                if current_prices:
                    await self.portfolio.mark_to_market(current_prices)

                # All instruments' open executions precede all close signals.
                for inst, bar in current_bars.items():
                    orders = strategies[inst].on_bar({**bar, "instrument_id": inst})
                    for order in orders:
                        if order.instrument_id not in ("", inst):
                            raise ValueError(
                                f"strategy order instrument {order.instrument_id!r} "
                                f"does not match {inst!r}"
                            )
                    if not pending[inst]:
                        pending[inst] = [
                            dataclasses.replace(order, instrument_id=inst)
                            for order in orders
                        ]

                # Check rebalancing
                if self.rebalancer and target_weights:
                    current_nav = self.portfolio.get_nav()
                    current_positions = self.portfolio.get_positions()
                    current_values = {
                        inst: current_positions.get(inst, 0) * current_prices.get(inst, 0)
                        for inst in instruments
                    }
                    current_total = sum(current_values.values()) or 1.0
                    current_w = {inst: v / current_total for inst, v in current_values.items()}
                    should, _reason = self.rebalancer.should_rebalance(
                        current_w, target_weights
                    )
                    if should:
                        rebalance_result = self.rebalancer.compute_trades(
                            current_values, target_weights, current_nav
                        )
                        for trade in rebalance_result.trades:
                            inst_id = trade["instrument_id"]
                            side = OrderSide.BUY if trade["side"] == "buy" else OrderSide.SELL
                            price = current_prices.get(inst_id, 0)
                            if price > 0:
                                qty = int(trade["value"] / price)
                                if qty > 0 and not pending[inst_id]:
                                    rebalance_bar = current_bars.get(inst_id, {})
                                    pending[inst_id].append(OrderEvent(
                                        instrument_id=inst_id,
                                        side=side,
                                        quantity=qty,
                                        price=price,
                                        order_type=OrderType.MARKET,
                                        daily_volume=int(rebalance_bar.get("volume") or 0) or None,
                                        timestamp=rebalance_bar.get("timestamp", now_tehran()),
                                    ))

                equity_curve.append(
                    EquityPoint(
                        timestamp=ts or now_tehran(),
                        nav=self.portfolio.get_nav(),
                        cash=self.portfolio.get_cash(),
                        positions_value=self.portfolio.get_positions_value(),
                    )
                )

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
                    "instruments": instruments,
                    "allocation_method": self.allocator.method,
                    "allocations": allocations,
                    "allocation_remaining": allocation_remaining,
                    "execution_timing": "next_open",
                    "dropped_last_bar_signals": sum(len(v) for v in pending.values()),
                },
            )
            return Result.ok(result)
        except Exception as e:
            logger.error("Portfolio backtest failed: %s", e)
            return Result.fail(str(e))
