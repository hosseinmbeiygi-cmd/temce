"""Task 2: execution_timing — next_open (default) vs same_close."""

import pytest


def _bars(n=30):
    return [
        {
            "instrument_id": "X",
            "timestamp": f"2024-01-{i + 1:02d}",
            "open": 100.0 + i,
            "high": 101.0 + i,
            "low": 99.0 + i,
            "close": 100.5 + i,
            "volume": 2_000_000,
        }
        for i in range(n)
    ]


class AlwaysBuy:
    """Signals a 1-share buy on every bar at bar close."""

    def __init__(self):
        self.ctx = None

    def set_context(self, ctx):
        self.ctx = ctx

    def reset(self):
        pass

    def on_bar(self, bar):
        from backtesting.types import OrderEvent, OrderSide

        return [
            OrderEvent(
                instrument_id="X", side=OrderSide.BUY, quantity=1,
                price=bar["close"], daily_volume=2_000_000,
            )
        ]


def test_same_close_fills_at_signal_bar_close():
    from backtesting.engine.simulator import BacktestSimulator

    bars = _bars()
    sim = BacktestSimulator(execution_timing="same_close")
    res = sim.run(AlwaysBuy(), data=bars)
    assert res.success, res.error
    fills = res.value.trades
    assert len(fills) == len(bars)
    for f, b in zip(fills, bars, strict=False):
        # fill price = bar close ± slippage (slippage small vs 1.0 bar step)
        assert abs(f.price - b["close"]) < 0.2, (f.price, b["close"])


def test_next_open_fills_at_next_bar_open():
    from backtesting.engine.simulator import BacktestSimulator

    bars = _bars()
    sim = BacktestSimulator(execution_timing="next_open")
    res = sim.run(AlwaysBuy(), data=bars)
    assert res.success, res.error
    fills = res.value.trades
    # last bar's signal has no next bar → dropped
    assert len(fills) == len(bars) - 1
    for f, b in zip(fills, bars[1:], strict=False):
        assert abs(f.price - b["open"]) < 0.2, (f.price, b["open"])
    assert res.value.metadata["execution_timing"] == "next_open"


def test_default_timing_is_next_open():
    from backtesting.engine.simulator import BacktestSimulator

    assert BacktestSimulator().execution_timing == "next_open"


def test_missing_or_unrelated_open_cannot_fill_order():
    from backtesting.engine.simulator import BacktestSimulator

    bars = _bars(3)
    bars[1]["instrument_id"] = "OTHER"
    del bars[2]["open"]
    result = BacktestSimulator(execution_timing="next_open").run(AlwaysBuy(), data=bars)
    assert result.success, result.error
    assert result.value.trades == []


def test_next_fill_waits_for_matching_tradable_open_and_updates_strategy_position():
    from backtesting.engine.simulator import BacktestSimulator

    class BuyOnce(AlwaysBuy):
        def reset(self):
            self.observed = []

        def on_bar(self, bar):
            self.observed.append((bar["timestamp"], self.ctx.position("X")))
            return super().on_bar(bar) if len(self.observed) == 1 else []

    bars = _bars(7)
    bars[1]["instrument_id"] = "OTHER"
    bars[2]["execution_status"] = "halted"
    bars[3]["execution_status"] = "locked_buy_queue"
    bars[4]["execution_status"] = "unknown"
    bars[5]["open"] = None
    bars[6]["execution_status"] = "tradable"
    strategy = BuyOnce()
    result = BacktestSimulator(commission_pct=0.0, slippage_bps=0.0).run(strategy, data=bars)
    assert result.success, result.error
    assert [(fill.timestamp, fill.price) for fill in result.value.trades] == [(bars[6]["timestamp"], 106.0)]
    assert [position for _, position in strategy.observed] == [0, 0, 0, 0, 0, 0, 1]
    assert result.value.metadata["non_fillable_pending_bars"] == 4


def test_explicit_daily_provenance_never_falls_back_to_close_as_open():
    from backtesting.engine.simulator import BacktestSimulator

    bars = _bars(2)
    for bar in bars:
        del bar["open"]
        bar["execution_status"] = "tradable"
    result = BacktestSimulator().run(AlwaysBuy(), data=bars)
    assert result.success, result.error
    assert result.value.trades == []
    assert not result.value.metadata["close_only_execution_fallback"]


def test_duplicate_or_backdated_bars_cannot_manufacture_a_next_open():
    from backtesting.engine.simulator import BacktestSimulator

    bars = _bars(2)
    duplicate = [bars[0], {**bars[1], "timestamp": bars[0]["timestamp"]}]
    dup_result = BacktestSimulator().run(AlwaysBuy(), data=duplicate)
    assert not dup_result.success
    assert "duplicate backtest bar" in dup_result.error
    backward = BacktestSimulator().run(AlwaysBuy(), data=list(reversed(bars)))
    assert not backward.success
    assert "chronological order" in backward.error


def test_close_confirmed_stop_waits_through_lock_and_uses_gap_open_with_fees():
    from backtesting.engine.simulator import BacktestSimulator
    from backtesting.risk.stop_loss import StopLoss

    class BuyOnce(AlwaysBuy):
        def on_bar(self, bar):
            return super().on_bar(bar) if bar["timestamp"].endswith("01") else []

    bars = _bars(4)
    for bar in bars:
        bar["execution_status"] = "tradable"
    bars[1].update(open=100, close=90)
    bars[2].update(open=85, close=80, execution_status="locked_sell_queue")
    bars[3].update(open=65, close=66)
    sim = BacktestSimulator(commission_pct=0.01, slippage_bps=0.0)
    sim._stop_loss = StopLoss(pct=5.0)
    result = sim.run(BuyOnce(), initial_capital=10_000, data=bars)
    assert result.success, result.error
    buy, sell = result.value.trades
    assert (buy.timestamp, buy.price) == (bars[1]["timestamp"], 100.0)
    assert (sell.timestamp, sell.price) == (bars[3]["timestamp"], 65.0)
    assert (buy.commission, sell.commission) == pytest.approx((1.0, 0.65))
    assert sell.net_pnl == pytest.approx(-36.65)
    assert result.value.final_capital == pytest.approx(9963.35)
    assert [point.nav for point in result.value.equity_curve] == pytest.approx([10_000, 9989, 9979, 9963.35])


def test_broker_cannot_round_a_zero_share_liquidity_cap_up_to_one():
    from backtesting.engine.broker import Broker
    from backtesting.types import OrderEvent, OrderSide

    broker = Broker()
    order = OrderEvent(instrument_id="X", side=OrderSide.BUY, quantity=1, price=100, daily_volume=10)
    assert broker.submit_order_sync(order) is None


@pytest.mark.asyncio
async def test_portfolio_waits_for_executable_bar_and_includes_fees_in_sleeve_budget():
    from dataclasses import replace

    from backtesting.engine.portfolio_simulator import PortfolioBacktestSimulator

    class BuyOnce(AlwaysBuy):
        def on_bar(self, bar):
            if not bar["timestamp"].endswith("01"):
                return []
            return [replace(super().on_bar(bar)[0], quantity=10)]

    bars = _bars(3)
    bars[1].update(open=50.0, execution_status="locked_buy_queue")
    bars[2].update(open=100.0, close=100.0, execution_status="tradable")
    result = await PortfolioBacktestSimulator(commission_pct=0.01, slippage_bps=0.0).run(
        BuyOnce(), initial_capital=500.0, data_by_instrument={"X": bars},
    )
    assert result.success, result.error
    fill, = result.value.trades
    assert (fill.timestamp, fill.price, fill.quantity) == (bars[2]["timestamp"], 100.0, 4)
    assert fill.commission == pytest.approx(4.0)
    assert result.value.final_capital == pytest.approx(496.0)
    assert result.value.metadata["allocation_remaining"]["X"] == pytest.approx(96.0)
