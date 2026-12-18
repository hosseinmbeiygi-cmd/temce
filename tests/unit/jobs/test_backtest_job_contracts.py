from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock

import pytest

from core.result import Result
from jobs.definitions.backtest_jobs import BacktestExecutionJob, BacktestOptimizationJob
from jobs.job_context import JobContext


def _context(params: dict) -> JobContext:
    return JobContext(job_id="job-1", job_name="backtest", user_id="user-1", params=params)


@pytest.mark.asyncio
async def test_execution_job_uses_run_backtest_contract(monkeypatch) -> None:
    service = type("ServiceDouble", (), {})()
    service.run_backtest = AsyncMock(
        return_value=Result.ok(type("Response", (), {"id": "bt-1", "status": "completed"})())
    )
    service.run = AsyncMock(return_value=Result.fail("legacy contract must not be used"))
    monkeypatch.setattr("jobs.definitions.backtest_jobs.BacktestService", lambda: service)

    result = await BacktestExecutionJob().execute(
        _context(
            {
                "name": "daily test",
                "strategy_name": "moving_average_cross",
                "instrument_ids": ["فولاد"],
                "start_date": "2024-01-01",
                "end_date": "2024-02-01",
                "capital": 2_000_000,
                "data_source": "historical",
            }
        )
    )

    assert result.success is True
    assert result.data == {"backtest_id": "bt-1", "status": "completed"}
    service.run.assert_not_awaited()
    service.run_backtest.assert_awaited_once_with(
        name="daily test",
        symbols=["فولاد"],
        strategy_type="moving_average_cross",
        strategy_params={},
        start_date=date(2024, 1, 1),
        end_date=date(2024, 2, 1),
        capital=2_000_000,
        data_source="historical",
    )


@pytest.mark.asyncio
async def test_execution_job_rejects_invalid_dates_before_service_call(monkeypatch) -> None:
    service = type("ServiceDouble", (), {"run_backtest": AsyncMock()})()
    monkeypatch.setattr("jobs.definitions.backtest_jobs.BacktestService", lambda: service)

    result = await BacktestExecutionJob().execute(
        _context(
            {
                "strategy_name": "moving_average_cross",
                "instrument_ids": ["فولاد"],
                "start_date": "not-a-date",
                "end_date": "2024-02-01",
            }
        )
    )

    assert result.success is False
    assert "start_date" in result.error
    service.run_backtest.assert_not_awaited()


@pytest.mark.asyncio
async def test_optimization_job_uses_service_optimization_contract(monkeypatch) -> None:
    service = type("ServiceDouble", (), {})()
    service.optimize = AsyncMock(return_value=Result.ok({"best_params": {"fast": 5}}))
    monkeypatch.setattr("jobs.definitions.backtest_jobs.BacktestService", lambda: service)

    result = await BacktestOptimizationJob().execute(
        _context(
            {
                "strategy_name": "moving_average_cross",
                "param_grid": {"fast": [5, 10]},
                "instrument_ids": ["فولاد"],
                "start_date": "2024-01-01",
                "end_date": "2024-12-31",
                "capital": 3_000_000,
                "data_source": "historical",
                "windows": 3,
                "train_ratio": 0.7,
            }
        )
    )

    assert result.success is True
    assert result.data == {"best_params": {"fast": 5}}
    service.optimize.assert_awaited_once_with(
        strategy_name="moving_average_cross",
        param_grid={"fast": [5, 10]},
        symbol="فولاد",
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        capital=3_000_000,
        data_source="historical",
        windows=3,
        train_ratio=0.7,
    )


@pytest.mark.asyncio
async def test_optimization_job_fails_closed_without_param_grid(monkeypatch) -> None:
    service = type("ServiceDouble", (), {"optimize": AsyncMock()})()
    monkeypatch.setattr("jobs.definitions.backtest_jobs.BacktestService", lambda: service)

    result = await BacktestOptimizationJob().execute(
        _context({"strategy_name": "moving_average_cross", "instrument_ids": ["فولاد"]})
    )

    assert result.success is False
    assert "param_grid" in result.error
    service.optimize.assert_not_awaited()
