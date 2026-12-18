"""Opt-in post-market PostgreSQL backup job.

The scheduler registers this job, but it is deliberately disabled unless the
operator explicitly sets ``TEMCE_BACKUP_ENABLED=true``.  The job only exposes
the archive filename and size in its result; provider errors and connection
details are never returned to the job payload.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from jobs.base_job import BaseJob
from jobs.job_context import JobContext
from jobs.job_result import JobResult
from scripts.backup_postgres import create_backup, verify_backup

logger = logging.getLogger(__name__)
_JOB_NAME = "PostMarketBackupJob"


def _backup_enabled() -> bool:
    return os.getenv("TEMCE_BACKUP_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


async def _run_scheduled_backup() -> JobResult:
    if not _backup_enabled():
        result = JobResult.skipped_result(job_name=_JOB_NAME, reason="TEMCE_BACKUP_ENABLED is not true")
        result.data = {"enabled": False}
        return result

    try:
        archive = Path(await asyncio.to_thread(create_backup))
        if not archive.is_file():
            raise RuntimeError("backup command did not produce an archive")
        # A successful pg_dump process is not enough: validate that the custom
        # archive can be enumerated before reporting operational success.
        await asyncio.to_thread(verify_backup, archive.name)
        return JobResult.success_result(
            job_name=_JOB_NAME,
            data={"enabled": True, "filename": archive.name, "size_bytes": archive.stat().st_size},
        )
    except (Exception, SystemExit):
        logger.warning("%s failed; details are intentionally omitted", _JOB_NAME)
        return JobResult.failure(error="scheduled backup failed", job_name=_JOB_NAME)


class PostMarketBackupJob(BaseJob):
    """Run the operator-enabled backup after the post-market audit."""

    async def execute(self, context: JobContext) -> JobResult:
        return await _run_scheduled_backup()


__all__ = ["PostMarketBackupJob", "_run_scheduled_backup"]
