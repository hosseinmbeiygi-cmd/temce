"""Scheduled, read-only post-market integrity audit."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from jobs.base_job import BaseJob
from jobs.job_context import JobContext
from jobs.job_result import JobResult
from jobs.post_market_integrity import audit_historical_daily

DEFAULT_OUTPUT = Path("artifacts/operational/post_market_integrity.json")


def _write_report_atomic(output_path: Path, payload: dict[str, Any]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(output_path.name + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    temporary.replace(output_path)


async def _run_post_market_integrity(session: Any, output_path: Path) -> JobResult:
    report = await audit_historical_daily(session, max_gap_days=7)
    payload = report.as_dict()
    _write_report_atomic(output_path, payload)
    data = {"ok": report.ok, "checked": report.checked, "valid": report.valid, "counts": report.counts,
            "output": str(output_path)}
    if report.ok:
        return JobResult.success_result(job_name="PostMarketIntegrityJob", data=data)
    return JobResult(
        success=False,
        job_name="PostMarketIntegrityJob",
        message="post-market integrity audit found anomalies",
        error="; ".join(f"{key}={value}" for key, value in report.counts.items()),
        data=data,
    )


class PostMarketIntegrityJob(BaseJob):
    """Run the checker after Tehran market and historical sync windows."""

    async def execute(self, context: JobContext) -> JobResult:
        from jobs.definitions.gold_macro_jobs import _with_session

        configured = context.get_param("output_path") or os.environ.get("POST_MARKET_INTEGRITY_OUTPUT")
        output_path = Path(configured) if configured else DEFAULT_OUTPUT

        async def run(session: Any) -> JobResult:
            return await _run_post_market_integrity(session, output_path)

        return await _with_session(self._name, run)


__all__ = ["PostMarketIntegrityJob", "_run_post_market_integrity"]
