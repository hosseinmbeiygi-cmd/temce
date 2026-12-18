"""Cooperative cancellation flags for long-running queue jobs.

Cancellation is deliberately Redis-backed in worker mode.  A missing Redis
connection never makes a running job appear cancelled; the cancel request
itself fails closed so operators do not receive a false acknowledgement.
"""

from __future__ import annotations

from typing import Any

from core.logging import get_logger

logger = get_logger(__name__)

_PREFIX = "job:cancel:"
_TTL_SECONDS = 24 * 60 * 60


def _redis_client() -> Any | None:
    try:
        from core.cache import get_cache

        return get_cache().client
    except Exception:
        return None


def _key(job_id: str) -> str:
    return f"{_PREFIX}{job_id}"


async def request_cancel(job_id: str) -> bool:
    """Set a cancellation flag; return False when Redis is unavailable."""
    if not job_id:
        return False
    client = _redis_client()
    if client is None:
        return False
    try:
        return bool(await client.set(_key(job_id), "1", ex=_TTL_SECONDS))
    except Exception:
        logger.warning("Could not request cancellation for %s", job_id, exc_info=True)
        return False


async def is_cancel_requested(job_id: str) -> bool:
    """Read a cancellation flag; unavailable Redis means no observed flag."""
    if not job_id:
        return False
    client = _redis_client()
    if client is None:
        return False
    try:
        return bool(await client.get(_key(job_id)))
    except Exception:
        logger.warning("Could not read cancellation flag for %s", job_id, exc_info=True)
        return False


async def clear_cancel_request(job_id: str) -> None:
    client = _redis_client()
    if client is None or not job_id:
        return
    try:
        await client.delete(_key(job_id))
    except Exception:
        logger.debug("Could not clear cancellation flag for %s", job_id, exc_info=True)

