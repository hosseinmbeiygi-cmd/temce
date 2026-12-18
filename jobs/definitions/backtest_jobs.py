from __future__ import annotations

from datetime import date
from typing import Any

from core.logging import get_logger
from jobs.base_job import BaseJob
from jobs.job_context import JobContext
from jobs.job_result import JobResult

logger = get_logger(__name__)


def _create_backtest_service() -> Any:
    # Import the backtest stack only when an actual backtest is dispatched.
    from services.backtest_service import BacktestService

    return BacktestService()


# Preserve the existing in-module test/adapter seam.
BacktestService = _create_backtest_service


def _parse_date(value: Any, field_name: str) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be an ISO date (YYYY-MM-DD)") from exc


def _symbols_from_context(context: JobContext) -> list[str]:
    symbols = context.get_param("instrument_ids", context.get_param("symbols", []))
    if isinstance(symbols, str):
        symbols = [symbols]
    if not isinstance(symbols, list) or not all(isinstance(symbol, str) and symbol for symbol in symbols):
        raise ValueError("instrument_ids must be a non-empty list of symbols")
    if not symbols:
        raise ValueError("instrument_ids must be a non-empty list of symbols")
    return symbols


class BacktestExecutionJob(BaseJob):
    async def execute(self, context: JobContext) -> JobResult:
        try:
            strategy_name = context.get_param(
                "strategy_name", context.get_param("strategy_type", "moving_average_cross")
            )
            result = await BacktestService().run_backtest(
                name=context.get_param("name", f"job-{context.job_id}"),
                symbols=_symbols_from_context(context),
                strategy_type=strategy_name,
                strategy_params=context.get_param("strategy_params", {}),
                start_date=_parse_date(context.get_param("start_date"), "start_date"),
                end_date=_parse_date(context.get_param("end_date"), "end_date"),
                capital=float(context.get_param("capital", 1_000_000_000)),
                data_source=context.get_param("data_source", "auto"),
            )
        except (TypeError, ValueError) as exc:
            return JobResult.failure(str(exc), job_name=self.name)
        if result.success:
            value = result.value
            return JobResult.success_result(
                job_name=self.name,
                data={
                    "backtest_id": getattr(value, "id", value),
                    "status": getattr(value, "status", "queued"),
                },
            )
        return JobResult.failure(result.error or "Backtest execution failed", job_name=self.name)


class BacktestOptimizationJob(BaseJob):
    async def execute(self, context: JobContext) -> JobResult:
        try:
            strategy_name = context.get_param("strategy_name", "")
            param_grid = context.get_param("param_grid", {})
            if not strategy_name:
                raise ValueError("strategy_name is required")
            if not isinstance(param_grid, dict) or not param_grid or any(
                not isinstance(values, list) or not values for values in param_grid.values()
            ):
                raise ValueError("param_grid must contain at least one non-empty list")
            result = await BacktestService().optimize(
                strategy_name=strategy_name,
                param_grid=param_grid,
                symbol=_symbols_from_context(context)[0],
                start_date=_parse_date(context.get_param("start_date"), "start_date"),
                end_date=_parse_date(context.get_param("end_date"), "end_date"),
                capital=float(context.get_param("capital", 1_000_000_000)),
                data_source=context.get_param("data_source", "auto"),
                windows=int(context.get_param("windows", 5)),
                train_ratio=float(context.get_param("train_ratio", 0.7)),
            )
        except (TypeError, ValueError) as exc:
            return JobResult.failure(str(exc), job_name=self.name)
        if result.success:
            value = result.value
            if not isinstance(value, dict):
                return JobResult.failure("Backtest optimization returned an invalid result", job_name=self.name)
            return JobResult.success_result(
                job_name=self.name,
                data={"best_params": value.get("best_params", {})},
            )
        return JobResult.failure(result.error or "Backtest optimization failed", job_name=self.name)
