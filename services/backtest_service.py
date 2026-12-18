from __future__ import annotations

import asyncio
import threading
from collections.abc import Sequence
from datetime import date
from typing import Any

from backtesting.engine.simulator import BacktestSimulator
from backtesting.strategies.base import BaseStrategy
from backtesting.strategies.registry import get_strategy_registry, register_all_strategies
from backtesting.types import BacktestResult
from core.config import settings
from core.db_utils import safe_row_str
from core.ids import new_id
from core.logging import get_logger
from core.result import Result
from core.time import utc_now_naive
from core.trading_constants import TRADING_DAYS_PER_YEAR_TSE as _TDAYS
from ml.features.price_features import PriceFeatures
from ml.features.technical_features import TechnicalFeatures
from ml.models.registry import model_registry
from ml.types import FeatureMatrix
from repositories.backtest_repository import BacktestRepository
from schemas.api.backtest import BacktestResponse, BacktestResultResponse

logger = get_logger(__name__)


def _get_strategy_class(strategy_name: str) -> type[BaseStrategy] | None:
    registry = get_strategy_registry()
    if not registry.list_names():
        register_all_strategies()
    return registry.get(strategy_name)


def _compute_metrics(result: BacktestResult, risk_free_rate: float | None = None) -> dict[str, float]:
    """Compute all metrics using the dedicated metrics modules.

    Args:
        result: BacktestResult from the simulator
        risk_free_rate: Annualized risk-free rate. If None, uses Iranian market default (25%).
    """
    from backtesting.metrics.drawdown_metrics import DrawdownMetrics
    from backtesting.metrics.return_metrics import ReturnMetrics
    from backtesting.metrics.risk_free_rate import get_risk_free_rate
    from backtesting.metrics.risk_metrics import RiskMetrics
    from backtesting.metrics.trade_metrics import TradeMetrics

    # Use Iranian market risk-free rate if not specified
    if risk_free_rate is None:
        risk_free_rate = get_risk_free_rate("moderate")

    all_metrics: dict[str, float] = {}

    for name, compute in (
        ("risk", lambda: RiskMetrics.compute(result, risk_free_rate)),
        ("trade", lambda: TradeMetrics.compute(result)),
        ("return", lambda: ReturnMetrics.compute(result)),
        ("drawdown", lambda: DrawdownMetrics.compute(result)),
    ):
        try:
            all_metrics.update(compute())
        except (ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
            logger.warning("%s metrics failed: %s", name, exc, exc_info=True)

    # Ensure backward-compatible keys exist
    trading_days = len(result.equity_curve)
    years = trading_days / _TDAYS if trading_days > 0 else 1
    all_metrics.setdefault("total_return_pct", result.total_return_pct)
    all_metrics.setdefault("annualized_return_pct",
        round(((1 + result.total_return_pct / 100) ** (1 / years) - 1) * 100, 2) if years > 0 else 0.0)
    # Use DrawdownMetrics output if available, else fallback to result.max_drawdown
    all_metrics.setdefault("max_drawdown_pct", round(abs(all_metrics.get("max_drawdown", result.max_drawdown)), 2))

    # Round all float values
    return {k: round(v, 4) if isinstance(v, float) else v for k, v in all_metrics.items()}


def _benchmark_returns_for_equity(
    equity_curve: list[Any],
    benchmark_bars: list[dict[str, Any]],
) -> tuple[list[int], list[float], list[float]]:
    """Align benchmark close returns to the strategy's timestamped NAV points."""
    prices = {
        str(bar.get("timestamp")): float(bar.get("close", 0) or 0)
        for bar in benchmark_bars
        if float(bar.get("close", 0) or 0) > 0
    }
    indexes: list[int] = []
    strategy_returns: list[float] = []
    benchmark_returns: list[float] = []
    for index in range(1, len(equity_curve)):
        previous = prices.get(str(equity_curve[index - 1].timestamp))
        current = prices.get(str(equity_curve[index].timestamp))
        previous_nav = float(equity_curve[index - 1].nav)
        current_nav = float(equity_curve[index].nav)
        if previous and current and previous_nav > 0:
            indexes.append(index)
            strategy_returns.append(current_nav / previous_nav - 1.0)
            benchmark_returns.append(current / previous - 1.0)
    return indexes, strategy_returns, benchmark_returns


class BacktestService:
    def __init__(
        self,
        simulator: BacktestSimulator | None = None,
        repository: BacktestRepository | None = None,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> None:
        self.simulator = simulator or BacktestSimulator()
        self._repo = repository or BacktestRepository(owner_id=owner_id, tenant_id=tenant_id)
        self.owner_id = owner_id
        self.tenant_id = tenant_id
        self._runs: dict[str, dict[str, Any]] = {}  # fallback in-memory cache
        # The simulator runs in a worker thread, so cancellation must use a
        # thread-safe event rather than an asyncio-only primitive.
        self._cancel_events: dict[str, threading.Event] = {}
        # Serializes CPU-bound simulation off-loads (see run_backtest).
        self._run_lock = asyncio.Lock()

    def _run_is_owned(self, run: dict[str, Any] | None) -> bool:
        """Apply the same owner/tenant boundary to the in-memory fallback."""
        if run is None:
            return False
        return not (
            (self.owner_id is not None and run.get("owner_id") != self.owner_id)
            or (self.tenant_id is not None and run.get("tenant_id") != self.tenant_id)
        )

    async def run(
        self, strategy: BaseStrategy, capital: float | None = None, data: list[dict[str, Any]] | None = None
    ) -> Result[BacktestResult]:
        capital = capital or settings.backtest_default_capital
        # run() is synchronous (deterministic); no await needed
        return self.simulator.run(strategy, initial_capital=capital, data=data)

    async def optimize(
        self,
        *,
        strategy_name: str,
        param_grid: dict[str, list[Any]],
        symbol: str,
        start_date: date | None = None,
        end_date: date | None = None,
        capital: float = 1_000_000_000,
        data_source: str = "auto",
        windows: int = 5,
        train_ratio: float = 0.7,
    ) -> Result[dict[str, Any]]:
        """Run the real walk-forward optimizer on persisted historical data.

        This is an orchestration wrapper for scheduled jobs.  It deliberately
        fails closed when data or parameters are missing; it never fabricates
        a result or silently falls back to generated prices.
        """
        if not symbol:
            return Result.fail("symbol is required")
        if not param_grid or any(not values for values in param_grid.values()):
            return Result.fail("param_grid must contain non-empty parameter values")
        if windows < 2:
            return Result.fail("windows must be at least 2")
        if not 0 < train_ratio < 1:
            return Result.fail("train_ratio must be between 0 and 1")

        today = date.today()
        start = start_date or date(today.year - 3, 1, 1)
        end = end_date or today
        if start >= end:
            return Result.fail("start_date must be before end_date")

        data = await self._load_historical_data(symbol, start, end, source=data_source)
        if not data:
            return Result.fail(f"No historical data found for {symbol} in the specified date range")

        from backtesting.optimization.walk_forward import WalkForwardOptimizer

        optimizer = WalkForwardOptimizer(windows=windows, train_ratio=train_ratio)
        optimization = await optimizer.optimize(
            strategy_name=strategy_name,
            param_grid=param_grid,
            data=data,
            capital=capital,
            simulator=self.simulator,
        )
        if "error" in optimization:
            return Result.fail(str(optimization["error"]))
        return Result.ok(optimization)

    async def run_backtest(
        self,
        name: str,
        symbols: list[str] | None = None,
        strategy_type: str = "moving_average_cross",
        strategy_params: dict[str, Any] | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        capital: float = 1_000_000_000,
        data_source: str = "auto",
        commission_pct: float | None = None,
        slippage_bps: float | None = None,
        sizing_method: str = "fixed",
        sizing_value: float = 1000.0,
        stop_loss_pct: float | None = None,
        take_profit_pct: float | None = None,
        benchmark_symbol: str | None = None,
    ) -> Result[BacktestResponse]:
        try:
            run_id = new_id("bt")
            symbols = symbols or ["فولاد"]
            strategy_params = strategy_params or {}
            today = date.today()
            start = start_date or date(today.year - 1, 1, 1)
            end = end_date or today

            strategy_cls = _get_strategy_class(strategy_type)
            if strategy_cls is None:
                registry = get_strategy_registry()
                available = registry.list_names() or ["moving_average_cross", "momentum", "mean_reversion", "breakout", "rsi_reversion", "volatility_breakout"]
                return Result.fail(f"Unknown strategy '{strategy_type}'. Available: {', '.join(available)}")

            # Only pass parameters that the strategy class accepts
            import inspect
            sig = inspect.signature(strategy_cls.__init__)
            accepted = set(sig.parameters.keys()) - {"self"}

            strategy_kwargs: dict[str, Any] = {}
            for key, val in [
                ("instrument_id", symbols[0]),
                ("sizing_method", sizing_method),
                ("sizing_value", sizing_value),
            ]:
                if key in accepted:
                    strategy_kwargs[key] = val

            # Only pass strategy_params keys that the strategy accepts
            for key, val in strategy_params.items():
                if key in accepted:
                    strategy_kwargs[key] = val

            strategy = strategy_cls(**strategy_kwargs)

            # ── Load historical data ──
            data = await self._load_historical_data(symbols[0], start, end, source=data_source)
            if not data:
                return Result.fail(f"No historical data found for {symbols[0]} in the specified date range")

            if len(data) < 2:
                return Result.fail("Not enough dated sessions for a backtest; no return was calculated")
            if all("execution_status" in bar for bar in data) and not any(
                bar.get("execution_status") == "tradable" for bar in data
            ):
                return Result.fail("Historical prices were found but tradable execution was not verified; no return was calculated")

            # ── Pre-warm per-symbol ADV (audit F5) ──
            # The sync simulator reads ADV from the resolver cache to model
            # volume-based slippage with the symbol's real liquidity instead of
            # a generic default.
            try:
                from backtesting.engine.adv import get_adv_resolver

                await get_adv_resolver().resolve(symbols[0])
            except Exception:
                logger.debug("ADV pre-warm skipped for %s", symbols[0], exc_info=True)

            # ── ML-based strategy: pre-compute predictions ──
            if strategy_type == "ml_signal":
                return Result.fail(
                    "ML backtest requires dated out-of-sample forecasts; applying a current model to historical bars is disabled."
                )

            sources = sorted({str(bar.get("data_provenance") or "unspecified") for bar in data})
            executions_known = sum(bar.get("execution_status") == "tradable" for bar in data)
            dates = [str(bar["timestamp"])[:10] for bar in data]
            data_evidence = {
                "sources": sources,
                "available_sessions": len(data),
                "execution_verified_sessions": executions_known,
                "first_session": min(dates),
                "last_session": max(dates),
                "coverage_verified": False,
            }
            if "verified_tsetmc_ticks" in sources:
                data_warning = "Source: verified TSETMC trades. Order-queue fill, adjustments and calendar coverage are not guaranteed."
            else:
                data_warning = "Historical bars only. Missing execution evidence is not treated as an executable fill."

            # BUG FIX #7: Data quality validation
            data_quality_report = None
            try:
                from backtesting.data_quality.tick_validator import TickValidator
                validator = TickValidator()
                # Convert OHLCV bars to trade-like format for validator
                trade_like = [{"price": bar.get("close", 0), "volume": bar.get("volume", 0),
                               "timestamp": bar.get("timestamp")} for bar in data]
                quality_report = validator.validate_trades(trade_like)
                if quality_report.quality_score < 0.5:
                    logger.warning("Low data quality for %s: score=%.2f, warnings=%s",
                                   symbols[0], quality_report.quality_score, quality_report.warnings[:5])
                data_quality_report = {
                    "quality_score": round(quality_report.quality_score, 3),
                    "n_ticks_checked": quality_report.n_ticks_checked,
                    "n_bad_ticks": quality_report.n_bad_ticks,
                    "n_price_anomalies": quality_report.n_price_anomalies,
                    "warnings": quality_report.warnings[:10],
                }
            except Exception as dq_err:
                logger.debug("Data quality check skipped: %s", dq_err)

            # Create simulator with commission/slippage/SL/TP if provided
            simulator = self.simulator
            if commission_pct is not None or slippage_bps is not None or stop_loss_pct is not None or take_profit_pct is not None:
                from backtesting.engine.broker import Broker
                from backtesting.engine.simulator import BacktestSimulator

                broker_kwargs: dict[str, Any] = {}
                if commission_pct is not None:
                    broker_kwargs["commission_pct"] = commission_pct
                if slippage_bps is not None:
                    broker_kwargs["slippage_bps"] = slippage_bps
                simulator = BacktestSimulator(broker=Broker(**broker_kwargs))

            # Wire SL/TP if provided
            if stop_loss_pct is not None or take_profit_pct is not None:
                from backtesting.risk.stop_loss import StopLoss
                from backtesting.risk.take_profit import TakeProfit

                # ``BacktestSimulator`` is shared with the sync backtesting
                # package (which is opt-out of type checking), so its risk
                # hooks are attached dynamically here.
                if not hasattr(simulator, "_stop_loss"):
                    setattr(simulator, "_stop_loss", None)  # noqa: B010 - dynamic hook
                    setattr(simulator, "_take_profit", None)  # noqa: B010 - dynamic hook
                if stop_loss_pct is not None:
                    setattr(simulator, "_stop_loss", StopLoss(pct=stop_loss_pct))  # noqa: B010
                if take_profit_pct is not None:
                    setattr(simulator, "_take_profit", TakeProfit(pct=take_profit_pct))  # noqa: B010

            # Create cancel event for this run
            cancel_event = threading.Event()
            self._cancel_events[run_id] = cancel_event

            # Offload the CPU-bound simulation to a worker thread: awaiting
            # the sync core directly stalls the whole event loop (every other
            # endpoint freezes for the duration of the backtest).
            # The simulator is shared state (SL/TP wired above), so runs are
            # still serialized per service instance.
            try:
                async with self._run_lock:
                    result = await asyncio.to_thread(
                        simulator.run, strategy, capital, data, cancel_event=cancel_event
                    )
            finally:
                # Always release the control handle, including worker errors or
                # cancellation of the awaiting coroutine.
                self._cancel_events.pop(run_id, None)
            if not result.success:
                return Result.fail(result.error or "Backtest simulation failed")

            bt_result = result.value
            if bt_result is None:
                return Result.fail(result.error or "Backtest simulation returned no result")
            metrics = _compute_metrics(bt_result)
            benchmark_metrics: dict[str, float] = {}
            if benchmark_symbol:
                benchmark_data = await self._load_historical_data(
                    benchmark_symbol, start, end, source=data_source
                )
                indexes, strategy_returns, benchmark_returns = _benchmark_returns_for_equity(
                    bt_result.equity_curve, benchmark_data
                )
                if len(strategy_returns) >= 2:
                    from backtesting.metrics.benchmark_metrics import BenchmarkMetrics

                    aligned_points = [
                        bt_result.equity_curve[index]
                        for index in indexes
                    ]
                    benchmark_result = BacktestResult(
                        equity_curve=[
                            bt_result.equity_curve[indexes[0] - 1],
                            *aligned_points,
                        ]
                    )
                    benchmark_metrics = BenchmarkMetrics.compute(
                        benchmark_result, benchmark_returns
                    )
                benchmark_metrics["benchmark_available"] = float(bool(benchmark_data))
                benchmark_metrics["benchmark_observations"] = float(
                    len(benchmark_returns)
                )
                metrics.update(
                    {f"benchmark_{key}": value for key, value in benchmark_metrics.items()}
                )

            equity_curve = [
                {"timestamp": str(ep.timestamp), "nav": ep.nav, "cash": ep.cash, "positions_value": ep.positions_value}
                for ep in bt_result.equity_curve
            ]
            trades_list = [
                {
                    "instrument_id": getattr(t, "instrument_id", ""),
                    "side": str(getattr(t, "side", "")),
                    "quantity": getattr(t, "quantity", 0),
                    "price": getattr(t, "price", 0.0),
                    "pnl": getattr(t, "net_pnl", getattr(t, "pnl", 0.0)),
                }
                for t in bt_result.trades
            ]

            metadata = getattr(bt_result, "metadata", {})
            cancelled_by_simulator = isinstance(metadata, dict) and bool(metadata.get("cancelled"))
            run_status = "cancelled" if (cancel_event.is_set() or cancelled_by_simulator) else "completed"
            response = BacktestResultResponse(
                id=run_id,
                name=name,
                status=run_status,
                total_return_pct=metrics["total_return_pct"],
                annualized_return_pct=metrics["annualized_return_pct"],
                sharpe_ratio=metrics["sharpe_ratio"],
                max_drawdown_pct=metrics["max_drawdown_pct"],
                win_rate=metrics["win_rate"],
                total_trades=len(bt_result.trades),
                winning_trades=len([
                    t for t in bt_result.trades
                    if float(getattr(t, "net_pnl", getattr(t, "pnl", 0.0)) or 0.0) > 0
                ]),
                losing_trades=len([
                    t for t in bt_result.trades
                    if float(getattr(t, "net_pnl", getattr(t, "pnl", 0.0)) or 0.0) <= 0
                ]),
                initial_capital=capital,
                final_value=bt_result.final_capital,
                equity_curve=equity_curve,
                trades=trades_list,
                metrics=metrics,
                alpha=metrics.get("benchmark_alpha"),
                beta=metrics.get("benchmark_beta"),
                tracking_error=metrics.get("benchmark_tracking_error"),
                information_ratio=metrics.get("benchmark_information_ratio"),
                completed_at=utc_now_naive().isoformat(),
                data_quality={**(data_quality_report or {}), **data_evidence},
                data_source_warning=data_warning,
            )

            self._runs[run_id] = {
                **response.model_dump(),
                "owner_id": self.owner_id or "system",
                "tenant_id": self.tenant_id,
            }

            # Persist to database
            try:
                from domain.backtest.entities import BacktestRun as BacktestRunEntity
                from domain.backtest.trades import BacktestTrade as _BacktestTradeEntity
                from domain.common.enum_types import OrderSide

                run_entity = BacktestRunEntity(
                    id=run_id,
                    name=name,
                    strategy_name=strategy_type,
                    instrument_ids=symbols,
                    start_date=start,
                    end_date=end,
                    initial_capital=capital,
                    current_capital=bt_result.final_capital,
                    total_return_pct=metrics.get("total_return_pct", 0.0),
                    status=run_status,
                    parameters=strategy_params,
                    extra={**metrics, "equity_curve": equity_curve, "trades": trades_list},
                    created_by=self.owner_id or "system",
                )
                run_entity.start()
                if run_status == "completed":
                    run_entity.complete()
                else:
                    run_entity.status = "cancelled"
                    run_entity.mark_updated()
                await self._repo.save(run_entity)
                for fill in bt_result.trades:
                    is_buy = getattr(fill, "side", None) == OrderSide.BUY
                    fill_ts = getattr(fill, "timestamp", None)
                    fill_date = fill_ts.isoformat() if fill_ts else ""
                    trade_entity = _BacktestTradeEntity(
                        id=new_id(),
                        backtest_run_id=run_id,
                        instrument_id=getattr(fill, "instrument_id", ""),
                        side=getattr(fill, "side", OrderSide.BUY),
                        symbol=getattr(fill, "instrument_id", ""),
                        entry_price=getattr(fill, "price", 0.0) if is_buy else 0.0,
                        exit_price=getattr(fill, "price", 0.0) if not is_buy else 0.0,
                        quantity=getattr(fill, "quantity", 0),
                        entry_date=fill_date if is_buy else "",
                        exit_date=fill_date if not is_buy else "",
                        extra={
                            "order_id": getattr(fill, "order_id", ""),
                            "commission": getattr(fill, "commission", 0.0),
                            "slippage": getattr(fill, "slippage", 0.0),
                        },
                    )
                    await self._repo.save_trade(trade_entity)
            except Exception as save_err:
                logger.warning("Failed to persist backtest result: %s", save_err)

            return Result.ok(BacktestResponse(
                id=run_id,
                name=name,
                status=run_status,
                progress_pct=100.0,
                message=("Backtest cancelled" if run_status == "cancelled" else "Backtest completed successfully"),
            ))

        except Exception as e:
            logger.exception("Backtest failed")
            return Result.fail(str(e))

    async def run_multi_symbol(
        self,
        name: str,
        symbols: list[str],
        strategy_type: str = "moving_average_cross",
        strategy_params: dict[str, Any] | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        capital: float = 1_000_000_000,
        data_source: str = "auto",
        commission_pct: float | None = None,
        slippage_bps: float | None = None,
        sizing_method: str = "fixed",
        sizing_value: float = 1000.0,
        stop_loss_pct: float | None = None,
        take_profit_pct: float | None = None,
        benchmark_symbol: str | None = None,
    ) -> Result[dict[str, Any]]:
        """Run backtest on multiple symbols and return combined results."""
        results: list[dict[str, Any]] = []
        for symbol in symbols:
            single_result = await self.run_backtest(
                name=f"{name}-{symbol}",
                symbols=[symbol],
                strategy_type=strategy_type,
                strategy_params=strategy_params,
                start_date=start_date,
                end_date=end_date,
                capital=capital,
                data_source=data_source,
                commission_pct=commission_pct,
                slippage_bps=slippage_bps,
                sizing_method=sizing_method,
                sizing_value=sizing_value,
                stop_loss_pct=stop_loss_pct,
                take_profit_pct=take_profit_pct,
            )
            if single_result.success and single_result.value is not None:
                run_id = single_result.value.id
                full = await self.get_result(run_id)
                metrics = full.value if (full.success and full.value) else {}
                results.append({"symbol": symbol, "run_id": run_id, "status": "completed", "metrics": metrics})
            else:
                results.append({"symbol": symbol, "status": "failed", "error": single_result.error})

        return Result.ok({
            "strategy_type": strategy_type,
            "total_symbols": len(symbols),
            "successful": sum(1 for r in results if r["status"] != "failed"),
            "failed": sum(1 for r in results if r["status"] == "failed"),
            "results": results,
        })

    @staticmethod
    def _row_to_ohlcv(row) -> dict[str, Any]:
        """Convert a DB row (date, open, high, low, close, volume, value) to OHLCV dict."""
        return {
            "timestamp": str(row[0]) + "T09:00:00",
            "open": float(row[1]) if row[1] is not None else None,
            "high": float(row[2]) if row[2] is not None else None,
            "low": float(row[3]) if row[3] is not None else None,
            "close": float(row[4] or 0),
            "volume": int(row[5] or 0),
            "value": float(row[6] or 0),
        }

    async def _load_historical_data(
        self, symbol: str, start: date, end: date, source: str = "auto"
    ) -> list[dict[str, Any]]:
        """
        Load OHLCV data from database.

        Sources:
        - "auto": try adjusted historical prices, quotes, then stored intraday; never generate data
        - "historical": adjusted_price_reader only (multi-year daily, corporate-action adjusted)
        - "quotes": quotes table only (imported from CSV/JSON)
        - "intraday": aggregate stored intraday trades; identity must be unambiguous
        - "offline_tsetmc": reconciled official ticks, pure database read without BRSAPI
        """
        try:
            import jdatetime

            import core.database as _db
            from core.database import text

            if _db.async_session_factory is None:
                return []

            # Gregorian date strings for SQL queries that filter by trade_date (Gregorian column)
            greg_start = start.strftime("%Y-%m-%d") if hasattr(start, "strftime") else str(start)
            greg_end = end.strftime("%Y-%m-%d") if hasattr(end, "strftime") else str(end)

            # Jalali strings kept for queries that filter by trade_date_shamsi
            jalali_start = jdatetime.date.fromgregorian(date=start).strftime("%Y-%m-%d")
            jalali_end = jdatetime.date.fromgregorian(date=end).strftime("%Y-%m-%d")

            async with _db.async_session_factory() as session:
                if source == "official_daily":
                    result = await session.execute(text("""
                        SELECT trade_date,price_open,price_high,price_low,price_close,
                               trade_volume,trade_value,ins_code,trade_count,payload_sha256
                        FROM public.temce_tsetmc_daily_archive
                        WHERE (ins_code = :symbol OR symbol = :symbol)
                          AND trade_date BETWEEN :start AND :end
                        ORDER BY trade_date
                    """), {"symbol": symbol, "start": start, "end": end})
                    rows = result.fetchall()
                    if len({r[7] for r in rows}) > 1:
                        return []
                    return [dict(self._row_to_ohlcv(row), instrument_id=symbol, official_ins_code=row[7],
                                 observed_trades=row[8], data_provenance="official_tsetmc_daily",
                                 source_sha256=str(row[9]).strip(), execution_status="unknown")
                            for row in rows]

                if source == "offline_tsetmc":
                    result = await session.execute(text("""
                        SELECT gregorian_date,price_open,price_high,price_low,price_close,
                               volume,turnover,ins_code,trade_count,raw_sha256
                        FROM public.temce_offline_daily_bars
                        WHERE (ins_code = :symbol OR symbol = :symbol)
                          AND gregorian_date BETWEEN :start AND :end
                        ORDER BY gregorian_date
                    """), {"symbol": symbol, "start": start, "end": end})
                    rows = result.fetchall()
                    if len({r[7] for r in rows}) > 1:
                        logger.warning("Offline backtest needs an official instrument code for an ambiguous name")
                        return []
                    bars = []
                    for row in rows:
                        b = self._row_to_ohlcv(row)
                        b.update(instrument_id=symbol, official_ins_code=row[7], observed_trades=row[8],
                                 data_provenance="verified_tsetmc_ticks", source_sha256=str(row[9]).strip(),
                                 execution_status="tradable")
                        bars.append(b)
                    return bars

                # Source: historical daily - USE ADJUSTED PRICE READER
                if source in ("auto", "historical"):
                    from services.adjusted_price_reader import load_daily_candles_range

                    bars = await load_daily_candles_range(
                        session, symbol, greg_start, greg_end, adjusted=True, require_complete_ohlc=True
                    )
                    if bars:
                        logger.info("Loaded %d adjusted bars from adjusted_price_reader for %s", len(bars), symbol)
                        for b in bars:
                            b["instrument_id"] = symbol
                            b["timestamp"] = b["date"] + "T09:00:00"
                            b["data_provenance"] = "adjusted_historical"
                            b["execution_status"] = "unknown"
                        return bars

                # Source: quotes table
                if source in ("auto", "quotes"):
                    result = await session.execute(
                        text("""
                            WITH dated AS (
                                SELECT q.*, COALESCE(q.gregorian_date, CASE
                                    WHEN q.date BETWEEN :greg_start AND :greg_end
                                     AND q.date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN CAST(q.date AS date)
                                    WHEN q.date BETWEEN :jal_start AND :jal_end
                                     AND q.date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN jalali_to_gregorian(q.date)
                                    ELSE NULL END) AS session_day
                                FROM quotes q WHERE q.symbol = :symbol
                                  AND COALESCE(q.timeframe, '1d') = '1d'
                                  AND q.price_close > 0
                            )
                            SELECT DISTINCT session_day, COALESCE(price_open,price_first), price_high,
                                   COALESCE(price_low,price_min), price_close, volume, value,
                                   instrument_id, COALESCE(to_jsonb(dated)->>'execution_status','unknown')
                            FROM dated WHERE session_day BETWEEN :start AND :end ORDER BY session_day
                        """),
                        {"symbol": symbol, "start": start, "end": end,
                         "greg_start": greg_start, "greg_end": greg_end,
                         "jal_start": jalali_start, "jal_end": jalali_end},
                    )
                    rows = result.fetchall()
                    if rows:
                        logger.info("Loaded %d bars from quotes for %s", len(rows), symbol)
                        if len({r[0] for r in rows}) != len(rows) or len({r[7] for r in rows}) > 1:
                            logger.warning("Conflicting dated quotes for %s; refusing to merge instruments", symbol)
                            return []
                        bars = []
                        for row in rows:
                            b = self._row_to_ohlcv(row)
                            b.update(instrument_id=symbol, data_provenance="stored_quotes", execution_status=row[8])
                            bars.append(b)
                        return bars

                # Source: intraday trades aggregated to daily
                if source in ("auto", "intraday"):
                    result = await session.execute(
                        text("""
                            SELECT gregorian_date,
                                   (ARRAY_AGG(price ORDER BY time ASC, "row" ASC, source_key ASC))[1],
                                   MAX(price), MIN(price),
                                   (ARRAY_AGG(price ORDER BY time DESC, "row" DESC, source_key DESC))[1],
                                   SUM(volume), SUM(price * volume), ins_id
                            FROM brsapi_intraday_trades
                            WHERE symbol = :symbol AND gregorian_date BETWEEN :start AND :end
                              AND price > 0 AND volume > 0 AND canceled IS FALSE
                              AND ins_id IS NOT NULL AND ins_id <> ''
                            GROUP BY gregorian_date, ins_id
                            ORDER BY gregorian_date
                        """),
                        {"symbol": symbol, "start": start, "end": end},
                    )
                    rows = result.fetchall()
                    if rows:
                        logger.info("Loaded %d daily bars from intraday trades for %s", len(rows), symbol)
                        if len({r[7] for r in rows}) > 1:
                            return []
                        return [dict(self._row_to_ohlcv(row), instrument_id=symbol, official_ins_code=row[7],
                                     execution_status="unknown", data_provenance="stored_intraday_unverified")
                                for row in rows]

                return []
        except Exception as e:
            logger.warning("Failed to load historical data for %s: %s", symbol, e)
            return []

    async def get_available_symbols(self, start: date | None = None, end: date | None = None) -> list[dict[str, Any]]:
        """Get list of symbols with available data and their date ranges.
        Queries both brsapi_historical_daily and quotes tables.
        """
        try:
            import core.database as _db
            from core.database import text

            if _db.async_session_factory is None:
                return []

            async with _db.async_session_factory() as session:
                # Merge symbols from both historical tables
                result = await session.execute(text("""
                    SELECT symbol, MIN(date) as start_date, MAX(date) as end_date, COUNT(*) as bar_count
                    FROM (
                        SELECT symbol, date
                        FROM brsapi_historical_daily
                        WHERE price_close > 0
                        UNION ALL
                        SELECT symbol, date
                        FROM quotes
                        WHERE price_close > 0
                    ) combined
                    GROUP BY symbol
                    HAVING COUNT(*) > 10
                    ORDER BY bar_count DESC
                """))
                rows: list[Sequence[Any]] = list(result.fetchall())
                return [
                    {
                        "symbol": row[0],
                        "start_date": safe_row_str(row, idx=1, default=""),
                        "end_date": safe_row_str(row, idx=2, default=""),
                        "bar_count": row[3],
                    }
                    for row in rows
                ]
        except Exception as e:
            logger.warning("Failed to get available symbols: %s", e)
            return []

    async def get_data_stats(self) -> dict[str, Any]:
        """Get statistics about available backtest data."""
        try:
            from core.database import async_session_factory, text

            if async_session_factory is None:
                return {}

            async with async_session_factory() as session:
                stats = {}

                # Historical daily
                result = await session.execute(text("""
                    SELECT COUNT(*), COUNT(DISTINCT symbol), MIN(date), MAX(date)
                    FROM brsapi_historical_daily WHERE price_close > 0
                """))
                row = result.fetchone()
                stats["historical_daily"] = {
                    "total_bars": (row[0] if row is not None else 0) or 0,
                    "symbols": (row[1] if row is not None else 0) or 0,
                    "start_date": row[2] if row is not None else None,
                    "end_date": row[3] if row is not None else None,
                }

                # Intraday trades
                result = await session.execute(text("""
                    SELECT COUNT(*), COUNT(DISTINCT symbol), MIN(trade_date), MAX(trade_date)
                    FROM brsapi_intraday_trades WHERE price > 0
                """))
                row = result.fetchone()
                stats["intraday_trades"] = {
                    "total_trades": (row[0] if row is not None else 0) or 0,
                    "symbols": (row[1] if row is not None else 0) or 0,
                    "start_date": row[2] if row is not None else None,
                    "end_date": row[3] if row is not None else None,
                }

                # Quotes
                result = await session.execute(text("""
                    SELECT COUNT(*), COUNT(DISTINCT symbol), MIN(date), MAX(date)
                    FROM quotes WHERE price_close > 0
                """))
                row = result.fetchone()
                stats["quotes"] = {
                    "total_bars": (row[0] if row is not None else 0) or 0,
                    "symbols": (row[1] if row is not None else 0) or 0,
                    "start_date": row[2] if row is not None else None,
                    "end_date": row[3] if row is not None else None,
                }

                return stats
        except Exception as e:
            logger.warning("Failed to get data stats: %s", e)
            return {}

    async def list_runs(self) -> Result[list[dict[str, Any]]]:
        # Try DB first, fallback to in-memory
        try:
            db_result = await self._repo.list(page=1, page_size=500)
            if db_result.success and db_result.value and db_result.value.items:
                items = []
                for r in db_result.value.items:
                    items.append({
                        "id": r.id,
                        "name": r.name,
                        "status": r.status,
                        "strategy_type": r.strategy_name,
                        "symbols": r.instrument_ids,
                        "initial_capital": r.initial_capital,
                        "current_value": r.current_capital,
                        "total_return_pct": r.total_return_pct,
                        "created_at": r.created_at.isoformat() if r.created_at else None,
                    })
                return Result.ok(items)
        except Exception as e:
            logger.warning("Failed to list from DB: %s", e)
        return Result.ok(
            [
                run
                for run in self._runs.values()
                if self._run_is_owned(run)
            ]
        )

    async def get_run(self, run_id: str) -> Result[dict[str, Any] | None]:
        # Try DB first, fallback to in-memory
        try:
            db_result = await self._repo.get(run_id)
            if db_result.success and db_result.value:
                r = db_result.value
                return Result.ok({
                    "id": r.id,
                    "name": r.name,
                    "status": r.status,
                    "strategy_type": r.strategy_name,
                    "symbols": r.instrument_ids,
                    "initial_capital": r.initial_capital,
                    "current_value": r.current_capital,
                    "total_return_pct": r.total_return_pct,
                    "parameters": r.parameters,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                })
        except Exception as e:
            logger.warning("Failed to get run from DB: %s", e)
        run = self._runs.get(run_id)
        if run is not None and not self._run_is_owned(run):
            run = None
        return Result.ok(run)

    async def get_result(self, run_id: str) -> Result[dict[str, Any] | None]:
        # Try DB first (has full metrics in extra), then fallback to in-memory
        try:
            db_result = await self._repo.get(run_id)
            if db_result.success and db_result.value:
                r = db_result.value
                stored_metrics = dict(r.extra or {})
                return Result.ok({
                    "id": r.id,
                    "name": r.name,
                    "status": r.status,
                    "total_return_pct": r.total_return_pct,
                    "initial_capital": r.initial_capital,
                    "final_value": r.current_capital,
                    **stored_metrics,
                    "metrics": stored_metrics,
                })
        except Exception as e:
            logger.warning("Failed to get result from DB: %s", e)
        if run_id in self._runs:
            run = self._runs[run_id]
            if self._run_is_owned(run):
                return Result.ok(run)
        return Result.ok(None)

    async def cancel_run(self, run_id: str) -> Result[bool]:
        # Signal cancellation to running simulator
        cancel_event = self._cancel_events.get(run_id)
        memory_run = self._runs.get(run_id)
        in_scope = cancel_event is not None or self._run_is_owned(memory_run)
        if not in_scope:
            return Result.fail("Run not found")
        if cancel_event is not None:
            cancel_event.set()
            logger.info("Cancellation signaled for run %s", run_id)

        # Update status in memory cache
        if memory_run is not None and self._run_is_owned(memory_run):
            self._runs[run_id]["status"] = "cancelled"

        # Update status in DB
        try:

            db_result = await self._repo.get(run_id)
            if db_result.success and db_result.value:
                db_result.value.status = "cancelled"
                await self._repo.save(db_result.value)
        except Exception as e:
            logger.warning("Failed to update cancel status in DB: %s", e)

        if in_scope:
            return Result.ok(True)
        return Result.fail("Run not found")

    async def _inject_ml_predictions(
        self,
        bars: list[dict[str, Any]],
        symbol: str,
        strategy_params: dict[str, Any],
    ) -> None:
        """Pre-compute ML predictions for each bar and inject as 'predicted_change_pct'.

        Uses a trained model from ArtifactManager or trains a quick model on the fly
        using the bar data itself. Each bar gets a 'predicted_change_pct' field.
        """
        if len(bars) < 50:
            logger.warning("Not enough bars for ML prediction: %d < 50", len(bars))
            for b in bars:
                b["predicted_change_pct"] = 0.0
            return

        # Try to load a trained model
        model_id = strategy_params.get("model_id", f"xgboost_{symbol}")
        model = None

        from ml.artifacts import ArtifactManager
        artifact_mgr = ArtifactManager()
        try:
            model_obj, _ = artifact_mgr.load_model(model_id)
            model = model_obj
        except (OSError, ValueError, KeyError, RuntimeError, ImportError) as exc:
            logger.warning("Could not load ML model %s: %s; trying a fresh model", model_id, exc)
            try:
                model = model_registry.create("xgboost")
            except (ImportError, RuntimeError, ValueError) as create_exc:
                logger.warning("Fresh model creation failed: %s", create_exc)

        if model is None or not hasattr(model, "predict"):
            logger.warning("No ML model available for %s, using zero predictions", symbol)
            for b in bars:
                b["predicted_change_pct"] = 0.0
            return

        # Build features from bar data
        try:
            import pandas as pd

            df = pd.DataFrame(bars)
            if "close" not in df.columns or df["close"].isna().all():
                for b in bars:
                    b["predicted_change_pct"] = 0.0
                return

            # Build price features
            price_features = PriceFeatures(window_sizes=[5, 10, 20])
            pf = price_features.compute(df)

            # Build technical features
            rename_map = {"open": "price_open", "high": "price_high", "low": "price_low", "close": "price_close", "volume": "volume"}
            feature_df = df.rename(columns=rename_map)
            tech_features = TechnicalFeatures()
            tf = tech_features.compute(feature_df)

            # Combine
            combined = pf.to_df()
            tech_df = tf.to_df()
            for col in tech_df.columns:
                if col not in combined.columns:
                    combined[col] = tech_df[col]

            combined = combined.dropna()
            if combined.empty:
                for b in bars:
                    b["predicted_change_pct"] = 0.0
                return

            feature_names = [c for c in combined.columns if c not in ("date", "time", "symbol")]
            fm = FeatureMatrix(data=combined[feature_names], feature_names=feature_names)

            # Run predictions
            try:
                result = model.predict(fm)
                predictions = result.predictions
            except (ValueError, TypeError, KeyError, RuntimeError) as exc:
                logger.warning("ML prediction failed for %s; using zero predictions: %s", symbol, exc)
                predictions = [0.0] * len(fm.data)

            # Align predictions back to original bars (some may have been dropped by feature engineering)
            pred_idx = 0
            for i, bar in enumerate(bars):
                if i < len(bars) - len(predictions):
                    # Early bars that got dropped during feature engineering
                    bar["predicted_change_pct"] = 0.0
                else:
                    if pred_idx < len(predictions):
                        pct = float(predictions[pred_idx]) * 100
                        bar["predicted_change_pct"] = round(pct, 4)
                        pred_idx += 1
                    else:
                        bar["predicted_change_pct"] = 0.0

            logger.info(
                "Injected ML predictions for %s: %d bars, %d valid predictions",
                symbol, len(bars), pred_idx,
            )
        except Exception as e:
            logger.warning("ML prediction injection failed: %s", e)
            for b in bars:
                b["predicted_change_pct"] = 0.0

    def list_strategies(self) -> list[dict[str, Any]]:
        registry = get_strategy_registry()
        if not registry.list_names():
            register_all_strategies()
        return registry.list_strategies()

