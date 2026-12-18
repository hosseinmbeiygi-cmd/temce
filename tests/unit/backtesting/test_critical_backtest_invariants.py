from __future__ import annotations

from datetime import UTC, datetime
from threading import Event

import pytest


def test_explicit_zero_cost_overrides_are_honored():
    from backtesting.engine.broker import Broker, TransactionCostConfig
    from backtesting.types import OrderEvent
    from domain.common.enum_types import OrderSide

    broker = Broker(
        commission_pct=0.0,
        slippage_bps=0.0,
        config=TransactionCostConfig(
            base_slippage_bps=0.0,
            min_slippage_bps=0.0,
            volume_impact_factor=0.0,
        ),
    )
    fill = broker.submit_order_sync(
        OrderEvent(
            instrument_id="X",
            side=OrderSide.BUY,
            quantity=10,
            price=100.0,
            daily_volume=10_000,
        )
    )
    assert fill is not None
    assert fill.price == pytest.approx(100.0)
    assert fill.commission == pytest.approx(0.0)


def test_portfolio_rejects_unheld_sell_and_unaffordable_buy():
    from backtesting.engine.portfolio import PortfolioManager
    from backtesting.types import FillEvent
    from domain.common.enum_types import OrderSide

    portfolio = PortfolioManager()
    portfolio.reset(1_000.0)
    sell = FillEvent("sell", "X", OrderSide.SELL, 10, 100.0, commission=5.0)
    assert portfolio.update_fill_sync(sell) is False
    assert portfolio.get_cash() == pytest.approx(1_000.0)

    buy = FillEvent("buy", "X", OrderSide.BUY, 20, 100.0, commission=1.0)
    assert portfolio.update_fill_sync(buy) is False
    assert portfolio.get_position("X") == 0
    assert portfolio.get_cash() == pytest.approx(1_000.0)


def test_next_open_fill_has_execution_timestamp():
    from backtesting.engine.simulator import BacktestSimulator
    from backtesting.types import OrderEvent
    from domain.common.enum_types import OrderSide

    class OneBuy:
        def set_context(self, _ctx):
            pass

        def reset(self):
            pass

        def on_bar(self, bar):
            return [
                OrderEvent(
                    instrument_id="X",
                    side=OrderSide.BUY,
                    quantity=1,
                    price=bar["close"],
                    daily_volume=100_000,
                )
            ]

    t0 = datetime(2026, 1, 1, 9, tzinfo=UTC)
    t1 = datetime(2026, 1, 2, 9, tzinfo=UTC)
    bars = [
        {"instrument_id": "X", "timestamp": t0, "open": 100.0, "close": 100.0},
        {"instrument_id": "X", "timestamp": t1, "open": 101.0, "close": 101.0},
    ]
    result = BacktestSimulator().run(OneBuy(), data=bars)
    assert result.success, result.error
    assert result.value.trades[0].timestamp == t1


def test_cancel_event_stops_sync_simulation_and_marks_metadata():
    from backtesting.engine.simulator import BacktestSimulator

    cancel_event = Event()

    class CancelAfterFirstBar:
        def set_context(self, _ctx):
            pass

        def reset(self):
            pass

        def on_bar(self, _bar):
            cancel_event.set()
            return []

    bars = [
        {"instrument_id": "X", "timestamp": f"2026-01-{day:02d}", "open": 100.0, "close": 100.0}
        for day in range(1, 20)
    ]

    result = BacktestSimulator().run(CancelAfterFirstBar(), data=bars, cancel_event=cancel_event)

    assert result.success, result.error
    assert result.value.metadata["cancelled"] is True
    assert len(result.value.equity_curve) == 1


def test_range_reader_orders_rows_for_oldest_first_builder():
    from services.adjusted_price_reader import ADJUSTED_VIEW, build_range_query

    sql = build_range_query(ADJUSTED_VIEW, adjusted=True)
    assert "ORDER BY d.trade_date DESC" in sql


def test_stop_loss_attached_by_service_is_evaluated_by_simulator():
    from backtesting.engine.simulator import BacktestSimulator
    from backtesting.risk.stop_loss import StopLoss
    from backtesting.types import OrderEvent
    from domain.common.enum_types import OrderSide

    class BuyOnce:
        def __init__(self):
            self.sent = False

        def set_context(self, _ctx):
            pass

        def reset(self):
            self.sent = False

        def on_bar(self, bar):
            if self.sent:
                return []
            self.sent = True
            return [
                OrderEvent(
                    instrument_id="X",
                    side=OrderSide.BUY,
                    quantity=10,
                    price=bar["close"],
                    daily_volume=100_000,
                )
            ]

    simulator = BacktestSimulator(commission_pct=0.0, slippage_bps=0.0)
    simulator._stop_loss = StopLoss(pct=5.0)
    result = simulator.run(
        BuyOnce(),
        initial_capital=10_000,
        data=[
            {"instrument_id": "X", "timestamp": "2026-03-01", "open": 100.0, "close": 100.0},
            {"instrument_id": "X", "timestamp": "2026-03-02", "open": 100.0, "close": 90.0},
            {"instrument_id": "X", "timestamp": "2026-03-03", "open": 90.0, "close": 90.0},
        ],
    )
    assert result.success, result.error
    assert [fill.side for fill in result.value.trades] == [
        OrderSide.BUY,
        OrderSide.SELL,
    ]
    assert result.value.trades[-1].quantity == 10


def test_benchmark_beta_uses_matching_sample_variance():
    from datetime import datetime, timedelta

    from backtesting.metrics.benchmark_metrics import BenchmarkMetrics
    from backtesting.types import BacktestResult, EquityPoint

    start = datetime(2026, 1, 1)
    navs = [100.0, 110.0, 99.0, 118.8]
    result = BacktestResult(
        equity_curve=[
            EquityPoint(start + timedelta(days=i), nav, nav, 0.0)
            for i, nav in enumerate(navs)
        ]
    )
    metrics = BenchmarkMetrics.compute(result, [0.10, -0.10, 0.20])
    assert metrics["beta"] == pytest.approx(1.0)


def test_walk_forward_objective_uses_net_round_trip_win_rate():
    from backtesting.optimization.walk_forward import (
        _objective_function,
        _resolve_trade_pnls,
    )
    from backtesting.types import FillEvent
    from domain.common.enum_types import OrderSide

    fills = [
        FillEvent("b", "X", OrderSide.BUY, 1, 100.0),
        FillEvent("s", "X", OrderSide.SELL, 1, 101.0, commission=1.0, net_pnl=0.0),
    ]
    # A zero-valued buy fill must not be counted as a losing trade.
    fills[-1].net_pnl = 0.5
    assert _resolve_trade_pnls(fills) == [0.5]
    high_win = _objective_function(
        {
            "net_win_rate": 80.0,
            "net_profit": 10.0,
            "gross_profit": 20.0,
            "gross_loss": 10.0,
            "round_trips": 10,
            "sharpe": 0.0,
            "return_pct": 0.0,
            "max_dd": 0.0,
        }
    )
    low_win = _objective_function(
        {
            "net_win_rate": 50.0,
            "net_profit": 10.0,
            "gross_profit": 20.0,
            "gross_loss": 10.0,
            "round_trips": 10,
            "sharpe": 0.0,
            "return_pct": 0.0,
            "max_dd": 0.0,
        }
    )
    assert high_win > low_win


@pytest.mark.asyncio
async def test_backtest_report_preserves_run_identity_and_payload():
    from reports.builders.backtest_report_builder import BacktestReportBuilder

    result = await BacktestReportBuilder().build(
        {
            "id": "bt-1",
            "strategy_name": "ma",
            "status": "completed",
            "metrics": {"sharpe_ratio": 1.2},
            "equity_curve": [{"nav": 101.0}],
            "trades": [{"pnl": 1.0}],
        }
    )
    assert result.success
    assert result.value["run_id"] == "bt-1"
    assert result.value["equity_curve"] == [{"nav": 101.0}]
    assert result.value["trades"] == [{"pnl": 1.0}]


@pytest.mark.asyncio
async def test_portfolio_keeps_symbol_state_and_uses_next_open():
    from backtesting.engine.portfolio_simulator import PortfolioBacktestSimulator
    from backtesting.strategies.rule_based.moving_average_cross import (
        MovingAverageCrossStrategy,
    )

    def bars(symbol: str, base: float):
        return [
            {
                "instrument_id": symbol,
                "timestamp": f"2026-01-{i:02d}",
                "open": base + i,
                "close": base + i,
                "volume": 100_000,
            }
            for i in range(1, 8)
        ]

    result = await PortfolioBacktestSimulator().run(
        strategy=MovingAverageCrossStrategy(
            fast_period=1,
            slow_period=2,
            sizing_method="fixed",
            sizing_value=100,
        ),
        initial_capital=10_000,
        data_by_instrument={"A": bars("A", 100), "B": bars("B", 200)},
    )
    assert result.success, result.error
    assert result.value.trades
    assert {fill.instrument_id for fill in result.value.trades} == {"A", "B"}
    assert all(str(fill.timestamp).startswith("2026-01-") for fill in result.value.trades)


@pytest.mark.asyncio
async def test_portfolio_rebalance_returns_trades_without_iterable_error():
    from backtesting.engine.portfolio_simulator import PortfolioBacktestSimulator
    from backtesting.portfolio.rebalancer import Rebalancer, RebalanceRule
    from backtesting.strategies.rule_based.moving_average_cross import (
        MovingAverageCrossStrategy,
    )

    def bars(symbol: str):
        return [
            {
                "instrument_id": symbol,
                "timestamp": f"2026-02-{i:02d}",
                "open": 100.0 + i,
                "close": 100.0 + i,
                "volume": 100_000,
            }
            for i in range(1, 5)
        ]

    result = await PortfolioBacktestSimulator(
        rebalancer=Rebalancer(RebalanceRule(frequency_days=1)),
    ).run(
        strategy=MovingAverageCrossStrategy(
            fast_period=1,
            slow_period=2,
            sizing_method="fixed",
            sizing_value=100,
        ),
        initial_capital=10_000,
        data_by_instrument={"A": bars("A"), "B": bars("B")},
        target_weights={"A": 0.5, "B": 0.5},
    )
    assert result.success, result.error
