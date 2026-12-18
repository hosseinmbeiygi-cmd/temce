"""5,000-scenario backtest integrity suite over audited Tehran candles."""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

import pytest

from backtesting.engine.broker import Broker
from backtesting.engine.simulator import BacktestSimulator
from backtesting.strategies.base import BaseStrategy
from backtesting.types import OrderEvent
from domain.common.enum_types import OrderSide
from tests.stress.historical_fixtures import HistoricalTemplate, load_cleaned_daily_templates

SCENARIO_COUNT = 5_000
MINIMUM_HISTORICAL_BARS = 20
FEE_PROFILES = {
    "equity": 0.0125,
    "gold_fund": 0.0015,
    "option": 0.00103,
}


@lru_cache(maxsize=1)
def _historical_templates() -> tuple[HistoricalTemplate, ...]:
    return load_cleaned_daily_templates(
        limit=None,
        minimum_bars=MINIMUM_HISTORICAL_BARS,
    )


def _template(scenario: int) -> HistoricalTemplate:
    templates = _historical_templates()
    return templates[scenario % len(templates)]


def _bars(scenario: int) -> list[dict[str, Any]]:
    template = _template(scenario)
    instrument_id = template.symbol
    selected = template.bars[-20:]
    return [
        {
            "timestamp": f"{row['date']}T09:00:00",
            "instrument_id": instrument_id,
            "open": row["open"],
            "close": row["close"],
            "high": row["high"],
            "low": row["low"],
            "volume": row["volume"],
        }
        for row in selected
    ]


class _RoundTripStrategy(BaseStrategy):
    def __init__(self, instrument_id: str) -> None:
        super().__init__(name="stress-round-trip", sizing_method="fixed", sizing_value=10)
        self.instrument_id = instrument_id
        self.index = 0
        self.decisions: list[tuple[int, float]] = []

    def reset(self) -> None:
        self.index = 0
        self.decisions.clear()

    def on_bar(self, bar: dict[str, Any]) -> list[OrderEvent]:
        close = float(bar["close"])
        self.decisions.append((self.index, close))
        index = self.index
        self.index += 1
        if index == 0:
            return [OrderEvent(self.instrument_id, OrderSide.BUY, 10, close, daily_volume=10_000_000)]
        if index == 10:
            return [OrderEvent(self.instrument_id, OrderSide.SELL, 10, close, daily_volume=10_000_000)]
        return []


def _run(scenario: int, asset_class: str) -> dict[str, Any]:
    instrument = _template(scenario).symbol
    bars = _bars(scenario)
    # Real Tehran symbols are often quoted in tens or hundreds of thousands
    # of rials.  Size the isolated scenario account from the actual entry
    # price so a test failure reflects execution rules, not an artificial
    # one-million-rial cash ceiling.
    initial_capital = max(1_000_000.0, float(bars[0]["close"]) * 10 * 3)
    strategy = _RoundTripStrategy(instrument)
    fee = FEE_PROFILES[asset_class]
    simulator = BacktestSimulator(
        broker=Broker(
            commission_pct=fee,
            slippage_bps=0.0,
            average_daily_volume=10_000_000,
        )
    )
    result = simulator.run(strategy, initial_capital=initial_capital, data=bars)
    assert result.success and result.value is not None
    value = result.value
    fills = value.trades
    assert len(fills) >= 2
    buy, sell = fills[0], fills[-1]
    gross = (sell.price - buy.price) * min(buy.quantity, sell.quantity)
    commissions = sum(float(fill.commission) for fill in fills)
    expected_final = initial_capital + gross - commissions
    assert math.isclose(value.final_capital, expected_final, rel_tol=0.0, abs_tol=1e-6)
    assert 0.0 <= float(value.win_rate) <= 1.0
    assert float(value.max_drawdown) >= 0.0
    # Decisions are generated from the current bar only.  Prefix replay must
    # preserve every earlier decision even when future bars exist.
    prefix = _RoundTripStrategy(instrument)
    simulator.run(prefix, initial_capital=initial_capital, data=bars[:12])
    assert strategy.decisions[:12] == prefix.decisions
    return {
        "scenario": scenario,
        "source_symbol": _template(scenario).symbol,
        "source_path": _template(scenario).source_path.as_posix(),
        "asset_class": asset_class,
        "fee_profile": fee,
        "initial_capital": initial_capital,
        "gross_pnl": gross,
        "commissions": commissions,
        "final_capital": value.final_capital,
        "status": "PASSED",
    }


@pytest.mark.timeout(180)
def test_backtest_engine_5000_scenarios() -> None:
    templates = _historical_templates()
    records: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    asset_classes = tuple(FEE_PROFILES)
    for scenario in range(SCENARIO_COUNT):
        asset_class = asset_classes[scenario % len(asset_classes)]
        try:
            records.append(_run(scenario, asset_class))
        except Exception as exc:
            failures.append({"scenario": scenario, "asset_class": asset_class, "error": repr(exc)})
            records.append({"scenario": scenario, "asset_class": asset_class, "status": "FAILED", "error": repr(exc)})

    output = Path("artifacts/stress/backtest_5000_audit_results.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({
        "scenario_count": SCENARIO_COUNT,
        "data_source": "data/brsapi_cleaned/tsetmc-fund-candlestick",
        "historical_template_count": len(templates),
        "synthetic_fallback": False,
        "passed": SCENARIO_COUNT - len(failures),
        "failed": len(failures),
        "fee_profiles": FEE_PROFILES,
        "failures": failures,
        "scenarios": records,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    assert not failures, f"backtest stress failures: {failures[:3]}"

