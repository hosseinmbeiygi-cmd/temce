from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from core.logging import get_logger
from schemas.common.responses import ApiResponse

logger = get_logger(__name__)
router = APIRouter()

_REVISION_RE = re.compile(
    r"^\s*revision(?:\s*:\s*[^=]+)?\s*=\s*['\"]([^'\"]+)['\"]",
    re.MULTILINE,
)
_DOWN_REVISION_RE = re.compile(
    r"^\s*down_revision(?:\s*:\s*[^=]+)?\s*=\s*(.+)$",
    re.MULTILINE,
)


def _migration_heads_from_files(paths: tuple[Path, ...]) -> tuple[str, ...]:
    """Read migration graph metadata without importing every migration module.

    Readiness runs frequently and importing the full migration graph can take
    minutes on the Windows workspace because migration modules import SQLAlchemy
    and provider code.  The revision declarations are intentionally simple
    module constants, so parsing those declarations is sufficient for this
    read-only health check.
    """
    revisions: set[str] = set()
    down_revisions: set[str] = set()
    for path in paths:
        try:
            source = path.read_text(encoding="utf-8")
        except OSError:
            continue
        revision_match = _REVISION_RE.search(source)
        if not revision_match:
            continue
        revision = revision_match.group(1)
        revisions.add(revision)
        down_match = _DOWN_REVISION_RE.search(source)
        if down_match:
            down_revisions.update(re.findall(r"['\"]([^'\"]+)['\"]", down_match.group(1)))
    return tuple(sorted(revisions - down_revisions))


@lru_cache(maxsize=1)
def _expected_migration_heads() -> tuple[str, ...]:
    """Load the repository's Alembic heads without touching the database."""
    project_root = Path(__file__).resolve().parents[3]
    paths = tuple(sorted((project_root / "migrations" / "versions").glob("*.py")))
    return _migration_heads_from_files(paths)


@router.get("", summary="Health check", description="Basic health check endpoint")
async def health_check() -> ApiResponse[dict[str, str]]:
    return ApiResponse[dict[str, str]](
        success=True,
        data={
            "status": "ok",
            "timestamp": datetime.now(UTC).isoformat(),
            "service": "iran-market-platform",
        },
    )


@router.get("/ready", summary="Readiness check", description="Readiness probe for orchestration")
async def readiness() -> JSONResponse:
    """Report whether required runtime dependencies can serve requests.

    Liveness only answers whether the process is alive. Readiness verifies the
    database and Redis cache separately and returns HTTP 503 while either
    dependency is unavailable, so a load balancer will stop sending traffic.
    """
    checks: dict[str, dict[str, Any]] = {}

    try:
        from sqlalchemy import text

        from core.database import async_session_factory

        if async_session_factory is None:
            raise RuntimeError("database is not initialized")
        async with async_session_factory() as session:
            await session.execute(text("SELECT 1"))
            checks["database"] = {"status": "ok"}

            try:
                revision_result = await session.execute(
                    text("SELECT version_num FROM alembic_version")
                )
                revision = revision_result.scalar_one_or_none()
                heads = _expected_migration_heads()
                if len(heads) != 1 or not isinstance(revision, str) or revision != heads[0]:
                    raise RuntimeError("schema migration mismatch")
                checks["schema"] = {"status": "ok", "revision": revision}
            except Exception as exc:
                logger.warning("Readiness schema check failed: %s", type(exc).__name__)
                checks["schema"] = {"status": "error", "detail": "schema migration mismatch"}
    except Exception as exc:
        logger.warning("Readiness database check failed: %s", type(exc).__name__)
        checks["database"] = {"status": "error", "detail": "database unavailable"}
        checks["schema"] = {"status": "error", "detail": "schema unavailable"}

    try:
        from core.cache import get_cache

        cache = get_cache()
        if not cache.is_connected or not await cache.ping():
            raise RuntimeError("Redis is unavailable")
        checks["redis"] = {"status": "ok"}
    except Exception as exc:
        logger.warning("Readiness Redis check failed: %s", type(exc).__name__)
        checks["redis"] = {"status": "error", "detail": "redis unavailable"}

    # When live BrsApi traffic is enabled, its quota counter must be shared or
    # persisted across restarts. A process-only memory counter is deliberately
    # not readiness-safe because it can repeat requests after a restart.
    try:
        from brsapi.config import settings as brsapi_settings

        if brsapi_settings.enabled:
            from brsapi.budget import get_budget_governor

            budget = await get_budget_governor().stats()
            backend = (budget.get("governor") or {}).get("backend")
            if backend not in {"redis", "file"}:
                raise RuntimeError("persistent budget backend unavailable")
            checks["brsapi_budget"] = {"status": "ok", "backend": backend}
    except Exception as exc:
        logger.warning("Readiness BrsApi budget check failed: %s", type(exc).__name__)
        checks["brsapi_budget"] = {
            "status": "error",
            "detail": "persistent budget backend unavailable",
        }

    ready = all(check["status"] == "ok" for check in checks.values())
    body = ApiResponse[dict[str, Any]](
        success=ready,
        data={
            "status": "ready" if ready else "not_ready",
            "timestamp": datetime.now(UTC).isoformat(),
            "checks": checks,
        },
        error=None if ready else {"message": "One or more required dependencies are unavailable"},
    )
    return JSONResponse(status_code=200 if ready else 503, content=body.model_dump())


@router.get("/live", summary="Liveness check", description="Liveness probe for orchestration")
async def liveness() -> ApiResponse[dict[str, str]]:
    return ApiResponse[dict[str, str]](success=True, data={"status": "alive"})


@router.get("/full", summary="Full health check", description="Check status of all backend services: database, cache (Redis), and BrsAPI")
async def full_health() -> ApiResponse[dict[str, Any]]:
    checks: dict[str, dict[str, Any]] = {}
    overall = "ok"

    # ── Database check ───────────────────────────────
    db_start = time.monotonic()
    try:
        from core.database import async_session_factory

        if async_session_factory is None:
            db_status, db_detail = "down", "Database not initialised"
        else:
            async with async_session_factory() as session:
                from sqlalchemy import text
                await session.execute(text("SELECT 1"))
            db_status, db_detail = "ok", "PostgreSQL connected"
    except Exception as exc:
        logger.warning("Full health database check failed: %s", type(exc).__name__)
        db_status, db_detail = "error", "database unavailable"
    checks["database"] = {
        "status": db_status,
        "latency_ms": round((time.monotonic() - db_start) * 1000, 2),
        "detail": db_detail,
    }
    if db_status != "ok":
        overall = "degraded"

    # ── Redis / Cache check ──────────────────────────
    cache_start = time.monotonic()
    try:
        from core.cache import get_cache

        cache = get_cache()
        if not cache.is_connected:
            cache_status, cache_detail = "unavailable", "Redis not connected – using null cache"
        else:
            reachable = await cache.ping()
            cache_status, cache_detail = ("ok", "Redis connected") if reachable else ("unavailable", "Redis ping failed")
    except Exception as exc:
        logger.warning("Full health Redis check failed: %s", type(exc).__name__)
        cache_status, cache_detail = "error", "redis unavailable"
    checks["redis"] = {
        "status": cache_status,
        "latency_ms": round((time.monotonic() - cache_start) * 1000, 2),
        "detail": cache_detail,
    }
    if cache_status != "ok":
        overall = "degraded"

    # ── BrsAPI check ─────────────────────────────────
    brsapi_start = time.monotonic()
    try:
        from brsapi.client import get_client

        client = await get_client()
        if not client.is_ready:
            brsapi_status, brsapi_detail = "down", "BrsApiClient not started"
        else:
            health_info = await client.health()
            if health_info.get("reachable"):
                brsapi_status, brsapi_detail = "ok", "BrsApi.ir reachable"
            else:
                brsapi_status, brsapi_detail = "error", health_info.get("error", "Unknown BrsAPI error")
    except Exception as exc:
        logger.warning("Full health BrsApi check failed: %s", type(exc).__name__)
        brsapi_status, brsapi_detail = "error", "BrsApi unavailable"
    checks["brsapi"] = {
        "status": brsapi_status,
        "latency_ms": round((time.monotonic() - brsapi_start) * 1000, 2),
        "detail": brsapi_detail,
    }
    if brsapi_status != "ok":
        overall = "degraded"

    return ApiResponse[dict[str, Any]](
        # ``/health/full`` is a diagnostic report, not a readiness gate.
        # Keep the HTTP/envelope success bit true so the UI can render the
        # degraded dependency details.  ``/health/ready`` remains the
        # fail-closed 503 gate for traffic admission.
        success=True,
        data={
            "status": overall,
            "timestamp": datetime.now(UTC).isoformat(),
            "checks": checks,
        },
    )
