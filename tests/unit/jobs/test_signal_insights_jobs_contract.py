from __future__ import annotations

import pytest

from jobs.job_context import JobContext
from jobs.job_result import JobResult


@pytest.mark.asyncio
async def test_signal_insights_backtest_job_delegates_with_job_id(monkeypatch) -> None:
    from jobs.definitions.signal_insights_jobs import SignalInsightsBacktestJob

    captured: dict[str, object] = {}

    async def fake_run(params, *, cancel_check=None):
        captured["params"] = params
        captured["cancel_check"] = cancel_check
        return {"total_signals": 2}

    monkeypatch.setattr("jobs.definitions.signal_insights_jobs.run_signal_backtest", fake_run)
    result = await SignalInsightsBacktestJob().execute(
        JobContext(job_id="sig-job-1", job_name="SignalInsightsBacktestJob", params={"market": "stock"})
    )

    assert result.success
    assert result.data == {"total_signals": 2, "status": "completed"}
    assert captured["params"] == {"market": "stock"}
    assert callable(captured["cancel_check"])


@pytest.mark.asyncio
async def test_signal_insights_backtest_job_reports_cancellation(monkeypatch) -> None:
    from jobs.definitions.signal_insights_jobs import SignalInsightsBacktestJob
    from services.signal_insights_execution import SignalInsightsCancelled

    async def fake_run(_params, *, cancel_check=None):
        raise SignalInsightsCancelled()

    monkeypatch.setattr("jobs.definitions.signal_insights_jobs.run_signal_backtest", fake_run)
    result = await SignalInsightsBacktestJob().execute(
        JobContext(job_id="sig-job-2", job_name="SignalInsightsBacktestJob", params={})
    )

    assert isinstance(result, JobResult)
    assert result.cancelled is True
    assert result.data["status"] == "cancelled"


def test_signal_insights_jobs_are_exported_for_worker_registration() -> None:
    from jobs import definitions

    assert "SignalInsightsBacktestJob" in definitions.__all__
    assert "SignalInsightsWalkForwardJob" in definitions.__all__


@pytest.mark.asyncio
async def test_queue_consumer_acknowledges_cancelled_job_without_retry(monkeypatch) -> None:
    from jobs.queue_consumer import JobQueueConsumer

    class Dispatcher:
        async def dispatch(self, *_args, **_kwargs):
            return JobResult.cancelled_result(job_name="SignalInsightsBacktestJob")

    consumer = JobQueueConsumer(redis_client=None, dispatcher=Dispatcher(), token="")
    consumer._redis = lambda: object()  # type: ignore[method-assign]
    assert await consumer._handle_message(
        '{"job_name":"SignalInsightsBacktestJob","params":{},"job_id":"job-cancelled-1","attempt":1}'
    ) is True
    assert consumer.processed == 1

