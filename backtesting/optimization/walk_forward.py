"""
Walk-Forward Optimization (Enhanced)
=====================================

Splits data into in-sample (training) and out-of-sample (testing) windows,
optimizes on in-sample, and measures the rolling selection method on later bars.
This does not validate the final candidate on a separate holdout or prevent overfitting.

Enhancements over basic implementation:
1. Anchored walk-forward (expanding window) option
2. Parameter stability penalty across windows
3. Improved objective function
4. Walk-forward efficiency metric
5. Parameter consistency score
"""

from __future__ import annotations

import asyncio
import inspect
import itertools
import math
from collections import Counter
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any

from backtesting.engine.simulator import BacktestSimulator
from backtesting.metrics.deflated_sharpe import deflated_sharpe_ratio
from backtesting.metrics.trade_metrics import round_trip_pnls
from backtesting.strategies.registry import get_strategy_registry
from core.logging import get_logger
from core.trading_constants import TRADING_DAYS_PER_YEAR_GLOBAL

logger = get_logger(__name__)


def _has_ordered_timestamps(data: list[dict[str, Any]]) -> bool:
    """Reject ambiguous ordering before slicing so no timestamp is tested twice."""
    timestamps = []
    for bar in data:
        raw = bar.get("timestamp")
        if isinstance(raw, str):
            try:
                raw = datetime.fromisoformat(raw)
            except ValueError:
                return False
        if not isinstance(raw, datetime):
            return False
        timestamps.append(raw.astimezone(UTC) if raw.tzinfo is not None else raw.replace(tzinfo=UTC))
    return all(current < following for current, following in pairwise(timestamps))


def _make_strategy(cls: type, params: dict[str, Any], data: list[dict[str, Any]]) -> Any:
    """Instantiate a strategy with the instrument carried by the data.

    The synchronous simulator enforces instrument identity for next-open
    fills.  Omitting ``instrument_id`` turns every signal into a dropped order,
    which previously made walk-forward report zero trades on real data.
    """
    kwargs = {
        k: int(v) if isinstance(v, float) and v == int(v) else v
        for k, v in params.items()
    }
    accepted = inspect.signature(cls.__init__).parameters
    if "instrument_id" in accepted and "instrument_id" not in kwargs:
        instrument_id = next(
            (bar.get("instrument_id") for bar in data if bar.get("instrument_id")),
            "",
        )
        kwargs["instrument_id"] = instrument_id
    return cls(**kwargs)


def _resolve_trade_pnls(trades: list[Any]) -> list[float]:
    """Per-trade PnL sample for the walk-forward metrics.

    Strategy-level trade records expose a ``pnl`` attribute and are read
    directly — the contract this module has always used. Engine ``FillEvent``
    fills carry no per-fill PnL, so the canonical FIFO round-trip matcher in
    :mod:`backtesting.metrics.trade_metrics` is used instead of scoring every
    such trade as a non-win.
    """
    if trades and all(hasattr(t, "net_pnl") for t in trades):
        net_values = [float(getattr(t, "net_pnl", 0) or 0) for t in trades]
        if any(value != 0.0 for value in net_values):
            sell_values = [
                value
                for trade, value in zip(trades, net_values, strict=False)
                if str(getattr(getattr(trade, "side", ""), "value", getattr(trade, "side", ""))).lower() == "sell"
            ]
            if sell_values:
                return sell_values
            return net_values
    if trades and all(hasattr(t, "pnl") for t in trades):
        return [float(getattr(t, "pnl", 0) or 0) for t in trades]
    return round_trip_pnls(trades)


def _compute_metrics(equity: list[float], trades: list[Any]) -> dict[str, Any]:
    """Compute performance metrics for a single window.

    Every value is a finite number: the per-window ``gross_profit`` /
    ``gross_loss`` pair aggregates into the profit factor reported for the whole
    walk-forward run (a single window with no losing round trip has no finite
    ratio of its own, so no ``Infinity`` is ever produced here).
    """
    if len(equity) < 2 or not trades:
        return {
            "return_pct": 0,
            "sharpe": 0,
            "max_dd": 100,
            "win_rate": 0,
            "trades": 0,
            "gross_profit": 0.0,
            "gross_loss": 0.0,
        }

    total_return = ((equity[-1] / equity[0]) - 1) * 100
    returns = [(equity[i] / equity[i - 1]) - 1 for i in range(1, len(equity))]
    avg_r = sum(returns) / len(returns) if returns else 0
    n_r = len(returns)
    # WF-M1: sample std (ddof=1) consistent with RiskMetrics
    std_r = math.sqrt(sum((r - avg_r) ** 2 for r in returns) / (n_r - 1)) if n_r > 1 else 1
    sharpe = (avg_r / std_r) * math.sqrt(TRADING_DAYS_PER_YEAR_GLOBAL) if std_r > 0 else 0

    peak = equity[0]
    max_dd = 0.0
    for nav in equity:
        if nav > peak:
            peak = nav
        dd = (peak - nav) / peak if peak > 0 else 0
        max_dd = max(max_dd, dd)

    pnls = _resolve_trade_pnls(trades)
    winning = [p for p in pnls if p > 0]
    losing = [p for p in pnls if p < 0]
    gross_profit = sum(winning)
    gross_loss = -sum(losing)
    win_rate = (len(winning) / len(pnls) * 100) if pnls else 0

    return {
        "return_pct": round(total_return, 2),
        "sharpe": round(sharpe, 2),
        "max_dd": round(max_dd * 100, 2),
        "win_rate": round(win_rate, 1),
        # Explicit name makes it clear that wins are based on FIFO round-trip
        # PnL after both entry and exit costs, never on gross price movement.
        "net_win_rate": round(win_rate, 1),
        "trades": len(trades),
        "round_trips": len(pnls),
        "gross_profit": round(gross_profit, 6),
        "gross_loss": round(gross_loss, 6),
        "net_profit": round(gross_profit - gross_loss, 6),
        "expectancy": round((gross_profit - gross_loss) / len(pnls), 6) if pnls else 0.0,
    }


def _objective_function(metrics: dict[str, float], n_windows: int = 1) -> float:
    """Improved objective function for optimization.

    Prioritizes net-of-cost win rate while guarding against negative
    expectancy, excessive drawdown, and statistically weak trade counts.
    """
    sharpe = metrics.get("sharpe", 0)
    ret = metrics.get("return_pct", 0)
    dd = metrics.get("max_dd", 100)
    trades = metrics.get("round_trips", metrics.get("trades", 0))
    net_win_rate = max(0.0, min(100.0, metrics.get("net_win_rate", metrics.get("win_rate", 0.0)))) / 100.0
    net_profit = metrics.get("net_profit", 0.0)
    gross_profit = metrics.get("gross_profit", 0.0)
    gross_loss = metrics.get("gross_loss", 0.0)

    # Net win rate is the requested primary objective, but it is gated by
    # positive net expectancy so a parameter set cannot win with many tiny
    # gains and a single catastrophic loss.
    score = net_win_rate * 1.0
    score += sharpe * 0.25

    # Return component (diminishing returns above 50%)
    score += min(ret * 0.003, 0.3)

    # Drawdown penalty (severe for > 20%)
    dd_penalty = 0
    if dd > 20:
        dd_penalty = (dd - 20) * 0.01
    elif dd > 10:
        dd_penalty = (dd - 10) * 0.005
    score -= dd_penalty

    if net_profit <= 0:
        score -= 0.35
    elif gross_loss > 0 and gross_profit / gross_loss < 1.0:
        score -= min((gross_loss - gross_profit) / max(gross_profit + gross_loss, 1.0), 0.35)

    # Trade frequency: penalize too few trades (< 5) or too many (> 100)
    if trades < 5:
        score -= 0.2
    elif trades > 100:
        score -= 0.1

    return score


class WalkForwardOptimizer:
    """Walk-forward optimization with anchored mode and parameter stability."""

    def __init__(
        self,
        windows: int = 5,
        train_ratio: float = 0.7,
        max_workers: int | None = None,
        anchored: bool = False,
        stability_penalty: float = 0.1,
        embargo_pct: float = 0.01,
        purge_pct: float = 0.01,
    ) -> None:
        """
        Args:
            windows: Number of walk-forward windows
            train_ratio: Initial training share in anchored mode; per-fold training share in rolling mode
            max_workers: Max parallel optimization workers
            anchored: If True, use anchored (expanding) windows
            stability_penalty: Penalty weight for parameter instability (0-1)
            embargo_pct: Fraction of total data length dropped as a gap
                between train end and test start (plan.md F8/F9 — prevents a
                rolling-window indicator computed near the boundary from
                leaking test information into the train fold).
            purge_pct: Fraction of total data length dropped from the END of
                the train fold, on top of the embargo (same leakage source,
                applied to the train side).
        """
        self.windows = windows
        self.train_ratio = train_ratio
        self._max_workers = max_workers
        self.anchored = anchored
        self.stability_penalty = stability_penalty
        self.embargo_pct = embargo_pct
        self.purge_pct = purge_pct

    def _get_max_workers(self) -> int:
        if self._max_workers is not None:
            return self._max_workers
        try:
            from core.config import settings
            return getattr(settings, "backtest_max_optimization_workers", 4)
        except Exception:
            return 4

    async def _eval_combo(
        self,
        cls: type,
        combo: tuple,
        keys: list[str],
        train_data: list[dict[str, Any]],
        capital: float,
        simulator: BacktestSimulator,
    ) -> tuple[float, dict[str, Any], float]:
        """Evaluate a single parameter combination on train data.

        Returns ``(composite_score, params, is_sharpe)`` — the composite
        score still drives which combo wins the IS grid search, but the raw
        IS Sharpe is also returned so the caller can report walk-forward
        efficiency as Sharpe/Sharpe (plan.md F8/F9), not Sharpe/composite-score.
        """
        params = dict(zip(keys, combo, strict=False))
        try:
            strategy = _make_strategy(cls, params, train_data)
            result = simulator.run(strategy, initial_capital=capital, data=train_data)
            if not result.success:
                return (-1e9, params, 0.0)
            equity = [ep.nav for ep in result.value.equity_curve]
            trades = result.value.trades
            metrics = _compute_metrics(equity, trades)
            score = _objective_function(metrics)
            return (score, params, metrics["sharpe"])
        except Exception:
            # BT-11: log the failure so parameter combinations that crash are
            # visible in the logs rather than silently scoring -1e9.
            logger.warning(
                "BT-11: _eval_combo failed for params=%s — scored as -1e9",
                params,
                exc_info=True,
            )
            return (-1e9, params, 0.0)

    async def _optimize_window(
        self,
        cls: type,
        all_combos: list[tuple],
        keys: list[str],
        train_data: list[dict[str, Any]],
        capital: float,
        simulator: BacktestSimulator,
    ) -> tuple[dict[str, Any], float, float]:
        """Find best params for a single window.

        Returns ``(params, composite_score, is_sharpe)`` for the winning combo.
        """
        max_workers = self._get_max_workers()
        semaphore = asyncio.Semaphore(max_workers)

        async def _bounded_eval(combo: tuple) -> tuple[float, dict[str, Any], float]:
            async with semaphore:
                return await self._eval_combo(cls, combo, keys, train_data, capital, simulator)

        tasks = [_bounded_eval(combo) for combo in all_combos]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        best_score = -1e9
        best_params = {}
        best_is_sharpe = 0.0
        for r in results:
            if isinstance(r, Exception):
                continue
            score, params, is_sharpe = r
            if score > best_score:
                best_score = score
                best_params = params
                best_is_sharpe = is_sharpe

        return best_params, best_score, best_is_sharpe

    def _compute_parameter_stability(self, params_list: list[dict[str, Any]]) -> float:
        """Compute parameter stability across windows (0-1).

        Higher = more stable = better.
        Uses coefficient of variation for numeric params.
        """
        if len(params_list) < 2:
            return 1.0

        stability_scores = []

        # Get all parameter keys
        all_keys = set()
        for p in params_list:
            all_keys.update(p.keys())

        for key in all_keys:
            values = [p.get(key) for p in params_list if key in p]
            if not values or not all(isinstance(v, (int, float)) for v in values):
                # For non-numeric params, check if most common
                counter = Counter(str(v) for v in values)
                most_common_pct = counter.most_common(1)[0][1] / len(values)
                stability_scores.append(most_common_pct)
                continue

            # Coefficient of variation for numeric params
            vals = [float(v) for v in values]
            mean = sum(vals) / len(vals)
            if mean == 0:
                stability_scores.append(1.0)
                continue
            std = math.sqrt(sum((v - mean) ** 2 for v in vals) / len(vals))
            cv = std / abs(mean)
            # Convert CV to stability (lower CV = higher stability)
            stability_scores.append(max(0, 1 - cv))

        return sum(stability_scores) / len(stability_scores) if stability_scores else 1.0

    async def optimize(
        self,
        strategy_name: str,
        param_grid: dict[str, list[Any]],
        data: list[dict[str, Any]],
        capital: float,
        simulator: BacktestSimulator,
    ) -> dict[str, Any]:
        """Run walk-forward optimization with anchoring and stability analysis.

        Returns:
            Dict with strategy results, stability metrics, and recommendations.
        """
        registry = get_strategy_registry()
        cls = registry.get(strategy_name)
        if cls is None:
            return {"error": f"Strategy {strategy_name} not found"}

        if self.windows < 1:
            return {"error": "At least one walk-forward window is required"}
        window_size = len(data) // self.windows
        if window_size < 20:
            return {"error": "Not enough data for walk-forward optimization"}

        if not _has_ordered_timestamps(data):
            return {"error": "Walk-forward requires valid, unique timestamps in increasing order"}

        all_combos = list(itertools.product(*[param_grid[k] for k in param_grid]))
        keys = list(param_grid.keys())

        # F8/F9: embargo + purge gap (same sizing formula as
        # backtesting.experiment.purged_walk_forward.PurgedWalkForward) so a
        # rolling-window indicator computed near the train/test boundary
        # cannot leak information across it.
        embargo_bars = max(1, int(len(data) * self.embargo_pct))
        purge_bars = max(1, int(len(data) * self.purge_pct))

        oos_results = []
        all_params = []
        all_is_sharpes = []
        all_oos_sharpes = []
        all_oos_win_rates = []
        candidate_params: dict[str, Any] | None = None
        candidate_window: int | None = None
        candidate_train_end: int | None = None

        # Anchored mode trains from index zero and divides the remainder after
        # the initial training block into chronologically disjoint test folds.
        initial_split = int(len(data) * self.train_ratio)
        validation_size = len(data) - initial_split

        for w in range(self.windows):
            if self.anchored:
                start = 0
                split = initial_split + w * validation_size // self.windows
                end = initial_split + (w + 1) * validation_size // self.windows
            else:
                start = w * window_size
                end = start + window_size
                split = start + int(window_size * self.train_ratio)

            train_end = max(start, split - purge_bars)
            test_start = min(end, split + embargo_bars)
            train_data = data[start:train_end]
            test_data = data[test_start:end]

            if len(test_data) < 10 or len(train_data) < 10:
                continue

            # Optimize on train data
            best_params, is_score, is_sharpe = await self._optimize_window(
                cls, all_combos, keys, train_data, capital, simulator
            )

            if not math.isfinite(is_score) or is_score <= -1e9:
                continue

            # Candidate assignment is decided before any OOS simulation. The
            # latest valid training fit is kept even when its test run fails.
            candidate_params = dict(best_params)
            candidate_window = w + 1
            candidate_train_end = train_end

            # Evaluate the selection method on this fold's untouched bars.
            try:
                strategy = _make_strategy(cls, best_params, test_data)
                result = simulator.run(strategy, initial_capital=capital, data=test_data)
                if result.success:
                    equity = [ep.nav for ep in result.value.equity_curve]
                    trades = result.value.trades
                    oos_metrics = _compute_metrics(equity, trades)
                    oos_metrics["window"] = w + 1
                    oos_metrics["params"] = best_params
                    oos_metrics["train_end_index_exclusive"] = train_end
                    oos_metrics["test_start_index"] = test_start
                    oos_metrics["test_end_index_exclusive"] = end
                    oos_metrics["n_oos_observations"] = max(len(equity) - 1, 0)
                    oos_results.append(oos_metrics)
                    all_params.append(best_params)
                    all_is_sharpes.append(is_sharpe)
                    all_oos_sharpes.append(oos_metrics["sharpe"])
                    all_oos_win_rates.append(oos_metrics.get("net_win_rate", 0.0))
            except Exception:
                # BT-11: log OOS window failures so silent skips are visible.
                logger.warning(
                    "BT-11: OOS validation failed for window %d params=%s",
                    w + 1,
                    best_params,
                    exc_info=True,
                )
                continue

        if not oos_results:
            return {"error": "No valid walk-forward results"}

        # Compute aggregate metrics
        avg_return = sum(r["return_pct"] for r in oos_results) / len(oos_results)
        avg_sharpe = sum(r["sharpe"] for r in oos_results) / len(oos_results)
        consistency = sum(1 for r in oos_results if r["return_pct"] > 0) / len(oos_results) * 100

        # Parameter stability
        param_stability = self._compute_parameter_stability(all_params)

        # Walk-forward efficiency (OOS Sharpe / IS Sharpe — plan.md F8/F9).
        # Previously divided OOS Sharpe by the average composite
        # _objective_function score (a blend of Sharpe/return/drawdown/trade
        # -count, not a Sharpe), which is a unit mismatch.
        # Consistent arithmetic mean over ALL evaluated windows (including
        # non-positive IS Sharpes) is used (R1): a positive-only numerator with
        # an all-window denominator would understate the IS mean and inflate WFE.
        is_sharpe_avg = sum(all_is_sharpes) / max(len(all_is_sharpes), 1)
        wf_efficiency = avg_sharpe / max(is_sharpe_avg, 0.01) if is_sharpe_avg > 0 else 0

        # Overfitting score (lower is better)
        overfitting_score = 100 - (consistency * 0.4 + param_stability * 30 + wf_efficiency * 30)
        overfitting_score = max(0, min(100, overfitting_score))

        # Deflated Sharpe Ratio (plan.md F8/F9/C3/C4): corrects the OOS
        # Sharpe for the multiple-testing bias. The grid was searched once per
        # fold, so the total number of trials is the per-window grid size
        # times the number of evaluated folds (R2), not just one window's grid.
        total_oos_observations = sum(r.get("n_oos_observations", 0) for r in oos_results)
        n_trials = len(all_combos) * max(len(oos_results), 1)
        dsr = deflated_sharpe_ratio(
            sharpe_observed=avg_sharpe,
            n_trials=n_trials,
            n_observations=max(total_oos_observations, 1),
        )

        # Profit factor over the out-of-sample folds (plan.md §7 / acceptance
        # gate): aggregate gross profit and gross loss across folds rather than
        # averaging per-fold ratios. ``None`` when no fold recorded a losing
        # round trip — never the non-standard JSON value ``Infinity``.
        gross_profit = sum(r.get("gross_profit", 0.0) for r in oos_results)
        gross_loss = sum(r.get("gross_loss", 0.0) for r in oos_results)
        profit_factor = round(gross_profit / gross_loss, 4) if gross_loss > 0 else None

        return {
            "strategy": strategy_name,
            # Deprecated compatibility alias; never selected using OOS results.
            "best_params": candidate_params,
            "candidate_params": candidate_params,
            "candidate_selection": "latest_successful_training_fold",
            "candidate_window": candidate_window,
            "candidate_train_end_index_exclusive": candidate_train_end,
            "independent_holdout_evaluated": False,
            "oos_results": oos_results,
            "avg_oos_return": round(avg_return, 2),
            "avg_oos_sharpe": round(avg_sharpe, 2),
            "avg_oos_net_win_rate": round(
                sum(all_oos_win_rates) / max(len(all_oos_win_rates), 1), 2
            ),
            "consistency": round(consistency, 1),
            "parameter_stability": round(param_stability, 3),
            "walk_forward_efficiency": round(wf_efficiency, 3),
            "overfitting_score": round(overfitting_score, 1),
            "n_windows": len(oos_results),
            "n_windows_requested": self.windows,
            "anchored": self.anchored,
            "embargo_bars": embargo_bars,
            "purged_bars": purge_bars,
            "is_sharpes": all_is_sharpes,
            "oos_sharpes": all_oos_sharpes,
            "oos_net_win_rates": all_oos_win_rates,
            "deflated_sharpe": dsr,
            "profit_factor": profit_factor,
            "recommendation": (
                "Research only. The reported out-of-sample metrics describe the fold-by-fold selection "
                "method, not an independent holdout for the final candidate. Reserve untouched future "
                "data for validation before considering deployment. Past results do not guarantee future results."
            ),
        }
