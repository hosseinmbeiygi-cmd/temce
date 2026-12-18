from __future__ import annotations

from jobs.base_job import BaseJob
from jobs.cancellation import clear_cancel_request, is_cancel_requested
from jobs.job_context import JobContext
from jobs.job_result import JobResult
from services.signal_insights_execution import (
    SignalInsightsCancelled,
    run_signal_backtest,
    run_signal_walk_forward,
)


async def _cancel_check(job_id: str) -> bool:
    return await is_cancel_requested(job_id)


class SignalInsightsBacktestJob(BaseJob):
    async def execute(self, context: JobContext) -> JobResult:
        try:
            data = await run_signal_backtest(
                context.params,
                cancel_check=lambda: _cancel_check(context.job_id),
            )
        except SignalInsightsCancelled:
            await clear_cancel_request(context.job_id)
            return JobResult.cancelled_result(job_name=self.name, message="Signal backtest cancelled")
        except Exception as exc:
            return JobResult.failure(str(exc), job_name=self.name)
        finally:
            await clear_cancel_request(context.job_id)
        return JobResult.success_result(
            job_name=self.name,
            data={**data, "status": "completed"},
        )


class SignalInsightsWalkForwardJob(BaseJob):
    async def execute(self, context: JobContext) -> JobResult:
        try:
            data = await run_signal_walk_forward(
                context.params,
                cancel_check=lambda: _cancel_check(context.job_id),
            )
        except SignalInsightsCancelled:
            await clear_cancel_request(context.job_id)
            return JobResult.cancelled_result(job_name=self.name, message="Walk-forward cancelled")
        except Exception as exc:
            return JobResult.failure(str(exc), job_name=self.name)
        finally:
            await clear_cancel_request(context.job_id)
        return JobResult.success_result(
            job_name=self.name,
            data={**data, "status": "completed"},
        )

