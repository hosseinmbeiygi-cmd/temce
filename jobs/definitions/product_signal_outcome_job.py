from __future__ import annotations

from jobs.base_job import BaseJob
from jobs.job_context import JobContext
from jobs.job_result import JobResult
from services.product_signal_outcomes import evaluate_pending_product_signals


class ProductSignalOutcomeJob(BaseJob):
    """Evaluate due option-product signals from canonical option history."""

    async def execute(self, context: JobContext) -> JobResult:
        del context
        try:
            data = await evaluate_pending_product_signals()
            return JobResult.success_result(job_name=self._name, data=data)
        except Exception as exc:  # pragma: no cover - defensive job boundary
            return JobResult.failure(str(exc), job_name=self._name)


__all__ = ["ProductSignalOutcomeJob"]
