"""System administration endpoints — kill switch + risk caps (سند v5.0 §15.3 + §19.3).

Provides the operational surfaces the on-call team uses during an
incident:
  - GET  /api/v1/system/kill-switch        — read current state
  - POST /api/v1/system/kill-switch/activate   — kill all new signals
  - POST /api/v1/system/kill-switch/revive     — re-enable (dual approval)

Endpoints sit behind role-based access control:
  - /activate requires the «مدیر» role (admin)
  - /revive requires dual approval per سند §19.3: two distinct roles
    with no single role covering both ``kill_switch:revive`` and any
    other sensitive permission (segregation of duties, §14.2).
"""

from __future__ import annotations

import contextlib
import time
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.dependencies import get_current_user, require_roles
from core.database import get_session
from core.logging import get_logger
from core.security.ime_rbac import (
    IMERole,
    dual_approval_check,
    role_has_permission,
)
from schemas.common.responses import ApiResponse
from services.kill_switch import kill_switch

logger = get_logger(__name__)
router = APIRouter(prefix="/system", tags=["system"])


def _roles_of(user: dict[str, Any]) -> list[str]:
    """Extract the role names from the JWT payload.

    سند §14.2: token carries the role set assigned to the user. The
    shape mirrors ``require_roles`` upstream so this stays consistent.
    """
    return [str(r) for r in user.get("roles", []) if r]


@router.get(
    "/kill-switch",
    summary="Read current kill-switch state (سند §15.3)",
)
async def get_kill_switch_state(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    state = kill_switch.status()
    return {
        "killed": state.killed,
        "by": state.by,
        "reason": state.reason,
        "at": state.at,
        "viewer_roles": _roles_of(user),
    }


@router.post(
    "/kill-switch/activate",
    dependencies=[Depends(require_roles(IMERole.ADMIN.value))],
    summary="Activate the kill switch (سند §15.3, §19.3)",
)
async def activate_kill_switch(
    payload: dict[str, Any] = Body(default_factory=dict),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    reason = str(payload.get("reason", "")).strip() or "unspecified"
    actor = _actor_id(user)
    state = await kill_switch.kill(actor, reason)
    logger.warning("Kill switch ACTIVATED by %s (role=%s): %s", actor, _roles_of(user), reason)
    return {"killed": state.killed, "by": state.by, "reason": state.reason, "at": state.at}


@router.post(
    "/kill-switch/revive",
    summary="Revive the kill switch — dual approval (سند §19.3 + §14.2)",
    dependencies=[Depends(require_roles(IMERole.ADMIN.value))],
)
async def revive_kill_switch(
    payload: dict[str, Any] = Body(default_factory=dict),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Two distinct approvers required per سند §19.3 step 3.

    The body must include an ``approver_roles`` list with at least two
    role names. We then enforce the segregation-of-duties matrix so no
    single role on the approver list covers both ``kill_switch:revive``
    and any other sensitive permission.
    """
    approver_roles = payload.get("approver_roles") or []
    if not isinstance(approver_roles, list) or not approver_roles:
        raise HTTPException(
            status_code=422,
            detail="approver_roles is required and must be a non-empty list",
        )
    approver_roles = [str(r) for r in approver_roles]

    caller_roles = set(_roles_of(user))
    if not set(approver_roles).issubset(caller_roles):
        raise HTTPException(
            status_code=403,
            detail="approver roles must be assigned to the authenticated caller",
        )

    ok, reason_msg = dual_approval_check(approver_roles, "kill_switch:revive")
    if not ok:
        raise HTTPException(status_code=403, detail=reason_msg)

    actor = _actor_id(user)
    try:
        state = await kill_switch.revive(actor, approver_roles=approver_roles)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    logger.warning(
        "Kill switch REVIVED by %s (initiator_role=%s, approvers=%s)",
        actor,
        _roles_of(user),
        approver_roles,
    )
    return {
        "killed": state.killed,
        "by": state.by,
        "reason": state.reason,
        "at": state.at,
        "approver_roles": approver_roles,
    }


def _actor_id(user: dict[str, Any]) -> str:
    """Return a stable actor identifier from the JWT payload.

    Falls back to a tagged role string when the token lacks ``sub`` so
    audit trails still carry a meaningful actor label in dev / test.
    """
    sub = user.get("sub") or user.get("user_id")
    if sub:
        return f"user:{sub}"
    return f"role:{','.join(_roles_of(user)) or 'anonymous'}"


# ── Helper: Permission check (سند §14.2) ─────────────────────────────────


@router.get(
    "/permissions/check",
    summary="Check whether the caller has a specific permission",
)
async def check_permission(permission: str, user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    """سند §14.2 diagnostic: returns whether any of the caller's roles
    carries the requested permission. Useful for the admin panel to
    enable/disable buttons.
    """
    roles = _roles_of(user)
    granted = [r for r in roles if role_has_permission(r, permission)]
    return {
        "permission": permission,
        "granted": bool(granted),
        "granted_by_roles": granted,
    }


# ── Data health aggregate (سلامت داده page) ───────────────────────────────
# The frontend /data-health page used to call this path and silently fall back
# to hardcoded demo numbers when it 404'd. Keep the response shape stable:
# metrics[] + sources[] + issues[], all derived from live checks below.

_SOURCE_META: dict[str, tuple[str, str]] = {
    "symbols": ("TSETMC — نمادها", "بورس تهران"),
    "index": ("شاخص بورس", "TSETMC Index"),
    "commodities": ("کالاهای جهانی", "BrsApi Commodity"),
    "gold_coin": ("طلا و سکه", "BrsApi Gold_Currency"),
    "currency": ("ارز", "BrsApi Currency"),
    "crypto": ("ارز دیجیتال", "BrsApi Crypto"),
    "ime_futures": ("بورس کالا — آتی", "IME Futures"),
    "ime_options": ("بورس کالا — اختیار", "IME Options"),
    "options": ("اختیار معامله (TSETMC)", "TSETMC Options"),
    "codal": ("کدال", "CODAL"),
}

_SOURCE_STATUS: dict[str, str] = {
    "ok": "connected",
    "stale": "degraded",
    "unknown": "degraded",
    "outdated": "degraded",  # stale rows, not a lost connection
    "missing": "disconnected",
    "error": "disconnected",
}


def _age_label(minutes: float | None) -> str:
    if minutes is None:
        return "—"
    if minutes < 60:
        return f"{minutes:.0f} دقیقه پیش"
    if minutes < 1440:
        return f"{minutes / 60:.1f} ساعت پیش"
    return f"{minutes / 1440:.1f} روز پیش"


def _metric(label: str, status: str, value: str, details: str, last_updated: str) -> dict[str, Any]:
    return {
        "label": label,
        "status": status,
        "value": value,
        "details": details,
        "icon": "",
        "lastUpdated": last_updated,
    }


@router.get(
    "/health",
    summary="Data health aggregate (services, sources, quality issues)",
    description=(
        "Live aggregates for the «سلامت داده» page: dependency checks (DB, Redis), "
        "BrsApi feed freshness, queue depths, per-source sync status, and data-quality "
        "issues derived from table freshness and recent sync failures."
    ),
)
async def data_health(session: AsyncSession = Depends(get_session)) -> ApiResponse[dict[str, Any]]:
    from apps.api.endpoints.data_admin import (
        _FRESHNESS_COLUMNS,
        _get_redis_queue_depths,
        _get_table_freshness,
        _get_table_row_estimates,
        _staleness_seconds,
    )
    from core.config import settings

    # Response cache: this aggregate runs ~30 queries (10 sources × sync status,
    # 7 MAX(freshness), row estimates). Under scheduler load it takes 3–12s and
    # the page polls every 60s, leaving the UI on skeletons. A 30s cache makes
    # every repeat load instant; the first request after expiry still pays it.
    cache_client = None
    with contextlib.suppress(Exception):
        from core.cache import get_cache

        cache_client = get_cache().client
    if cache_client is not None:
        with contextlib.suppress(Exception):
            import json as _json

            cached_raw = await cache_client.get("data:health:v1")
            if cached_raw:
                cached = _json.loads(cached_raw)
                return ApiResponse(
                    success=True,
                    data=cached,
                    cache_hit=True,
                    data_as_of=cached.get("timestamp"),
                )

    now = datetime.now(UTC)
    now_naive = now.replace(tzinfo=None)
    stamp = now.isoformat(timespec="seconds")

    # ── Database ─────────────────────────────────────────────────────
    db_start = time.monotonic()
    db_ok = True
    try:
        await session.execute(text("SELECT 1"))
    except Exception:
        logger.exception("data-health: database probe failed")
        db_ok = False
    db_latency_ms = round((time.monotonic() - db_start) * 1000, 1)

    row_estimates = await _get_table_row_estimates(session) if db_ok else {}
    total_rows = sum(row_estimates.values())

    # ── Redis + queue depths ─────────────────────────────────────────
    redis_ok = False
    redis_latency_ms: float | None = None
    with contextlib.suppress(Exception):
        from core.cache import get_cache

        cache = get_cache()
        redis_start = time.monotonic()
        if await cache.ping():
            redis_ok = True
            redis_latency_ms = round((time.monotonic() - redis_start) * 1000, 1)
    queue_depths = await _get_redis_queue_depths()

    # ── BrsApi last sync + 24h success rate ──────────────────────────
    last_sync: dict[str, Any] | None = None
    with contextlib.suppress(Exception):
        r = await session.execute(
            text("""
                SELECT status, items_count, completed_at, error_message
                FROM brsapi_sync_log
                ORDER BY completed_at DESC NULLS LAST
                LIMIT 1
            """)
        )
        row = r.fetchone()
        if row and row[2] is not None:
            last_sync = {
                "status": row[0],
                "items_count": int(row[1] or 0),
                "completed_at": row[2],
                "error": (row[3] or "")[:160] or None,
            }

    success_rate_24h: float | None = None
    with contextlib.suppress(Exception):
        r = await session.execute(
            text("""
                SELECT COUNT(*) FILTER (WHERE status = 'success') AS ok,
                       COUNT(*) AS total
                FROM brsapi_sync_log
                WHERE completed_at >= NOW() - INTERVAL '24 hours'
            """)
        )
        row = r.fetchone()
        if row and row[1]:
            success_rate_24h = round((int(row[0] or 0) / int(row[1])) * 100, 1)

    brsapi_age_min: float | None = None
    if last_sync:
        brsapi_age_min = round(max(0.0, (now_naive - last_sync["completed_at"]).total_seconds() / 60), 1)
    brsapi_status = "healthy"
    if last_sync is None:
        brsapi_status = "unknown"
    elif (brsapi_age_min is not None and brsapi_age_min > 60) or last_sync["status"] != "success":
        brsapi_status = "warning"

    # ── WebSocket connections ────────────────────────────────────────
    ws_connections = 0
    with contextlib.suppress(Exception):
        from api.ws_manager import get_armor_ws_manager

        ws_connections = get_armor_ws_manager().connection_count()

    # ── Metrics ──────────────────────────────────────────────────────
    metrics: list[dict[str, Any]] = [
        _metric(
            "پایگاه داده اصلی",
            "healthy" if db_ok else "error",
            f"{db_latency_ms:.0f} ms" if db_ok else "قطع",
            f"PostgreSQL — {len(row_estimates)} جدول، حدود {total_rows:,} رکورد",
            stamp,
        ),
        _metric(
            "Redis Cache",
            "healthy" if redis_ok else "error",
            f"{redis_latency_ms:.0f} ms" if redis_ok and redis_latency_ms is not None else ("متصل" if redis_ok else "قطع"),
            f"صف {queue_depths['queue']} | DLQ {queue_depths['dead_letter']}",
            stamp,
        ),
        _metric(
            "BrsApi",
            brsapi_status,
            _age_label(brsapi_age_min),
            (
                f"نرخ موفقیت ۲۴ ساعت: {success_rate_24h:.1f}٪"
                if success_rate_24h is not None
                else "بدون سابقه سینک در ۲۴ ساعت گذشته"
            ),
            stamp,
        ),
        _metric(
            "WebSocket",
            "healthy",
            f"{ws_connections} اتصال",
            "پخش زنده پیش‌محاسبه (Armor WS)",
            stamp,
        ),
        _metric(
            "صف پردازش",
            "healthy" if queue_depths["queue"] < 100 else "warning",
            f"{queue_depths['queue']} کار",
            "فعال" if settings.job_queue_enabled else "غیرفعال",
            stamp,
        ),
        _metric(
            "صف مرده (DLQ)",
            "healthy" if queue_depths["dead_letter"] == 0 else ("warning" if queue_depths["dead_letter"] < settings.dl_alert_threshold else "error"),
            f"{queue_depths['dead_letter']} کار",
            f"آستانه هشدار: {settings.dl_alert_threshold}",
            stamp,
        ),
    ]

    # ── Sources: reuse the /brsapi/sync-status computation ───────────
    sources: list[dict[str, Any]] = []
    try:
        from apps.api.endpoints.brsapi import (
            _SYNC_STATUS_SECTIONS,
            SECTIONS,
        )
        from apps.api.endpoints.brsapi import (
            sync_status as brsapi_sync_status,
        )

        sync_resp = await brsapi_sync_status(session=session)
        sync_data = sync_resp.data or {}

        # endpoint → (attempts, successes, avg_ms, last_success)
        attempt_stats: dict[str, tuple[int, int, float | None, Any]] = {}
        with contextlib.suppress(Exception):
            r = await session.execute(
                text("""
                    SELECT endpoint,
                           COUNT(*) AS total,
                           COUNT(*) FILTER (WHERE status = 'success') AS ok,
                           AVG(duration_ms) FILTER (WHERE status = 'success') AS avg_ms,
                           MAX(completed_at) FILTER (WHERE status = 'success') AS last_ok
                    FROM brsapi_sync_log
                    WHERE completed_at >= NOW() - INTERVAL '24 hours'
                    GROUP BY endpoint
                """)
            )
            for row in r.fetchall():
                attempt_stats[row[0]] = (
                    int(row[1] or 0),
                    int(row[2] or 0),
                    row[3],
                    row[4],
                )

        for key, entry in sync_data.items():
            meta = _SOURCE_META.get(key)
            if meta is None:
                continue
            section_id = _SYNC_STATUS_SECTIONS.get(key, (None, 0))[0]
            cfg = SECTIONS.get(section_id) if section_id else None
            endpoint_path = cfg["endpoint"].path if cfg else None
            attempts, successes, avg_ms, _last_ok = attempt_stats.get(
                endpoint_path or "", (0, 0, None, None)
            )
            error_rate = (
                round((1 - successes / attempts) * 100, 1) if attempts else None
            )
            last_sync_iso = entry.get("last_fetched")
            last_sync_label = "—"
            if last_sync_iso:
                with contextlib.suppress(Exception):
                    last_sync_label = datetime.fromisoformat(last_sync_iso).strftime("%Y-%m-%d %H:%M")

            sources.append({
                "source": meta[0],
                "type": meta[1],
                "status": _SOURCE_STATUS.get(str(entry.get("status")), "degraded"),
                "latency": f"{avg_ms:.0f} ms" if avg_ms is not None else "—",
                "lastSync": last_sync_label,
                "recordsCount": int(entry.get("record_count") or 0),
                "errorRate": f"{error_rate:.1f}%" if error_rate is not None else "—",
            })
    except Exception:
        logger.exception("data-health: BrsApi source aggregation failed")

    # ── Issues: stale/empty tables + recent sync failures ────────────
    issues: list[dict[str, Any]] = []
    freshness = await _get_table_freshness(session) if db_ok else {}

    async def _table_has_rows(table: str) -> bool:
        """pg_class.reltuples is -1/0 for tables never ANALYZEd; confirm emptiness."""
        with contextlib.suppress(Exception):
            r = await session.execute(
                text(f'SELECT EXISTS (SELECT 1 FROM "{table}")')  # noqa: S608
            )
            return bool(r.scalar())
        return True

    for table, latest_ts in freshness.items():
        description = _FRESHNESS_COLUMNS[table][1]
        rows_count = int(row_estimates.get(table, 0))
        is_empty = rows_count == 0
        if is_empty:
            # reltuples can read 0 for a table that was never ANALYZEd.
            is_empty = not await _table_has_rows(table)
        age_seconds = _staleness_seconds(latest_ts)
        severity: str | None = None
        if is_empty:
            severity = "critical"
            text_desc = f"جدول «{table}» هیچ رکوردی ندارد — {description}"
        elif age_seconds is None:
            severity = "major"
            text_desc = f"زمان داده برای «{table}» قابل تشخیص نیست — {description}"
        elif age_seconds > 30 * 86400:
            severity = "critical"
            text_desc = f"داده «{table}» بیش از ۳۰ روز به‌روزرسانی نشده — {description}"
        elif age_seconds > 7 * 86400:
            severity = "major"
            text_desc = f"داده «{table}» بیش از ۷ روز به‌روزرسانی نشده — {description}"
        elif age_seconds > 2 * 86400:
            severity = "minor"
            text_desc = f"داده «{table}» بیش از ۲ روز به‌روزرسانی نشده — {description}"
        if severity:
            issues.append({
                "id": f"table:{table}",
                "severity": severity,
                "source": "داده انبار",
                "description": text_desc,
                "affectedRecords": rows_count,
                "detectedAt": latest_ts or "—",
            })

    with contextlib.suppress(Exception):
        r = await session.execute(
            text("""
                SELECT left(coalesce(error_message, ''), 120) AS err,
                       COUNT(*) AS n,
                       MAX(completed_at) AS last_at
                FROM brsapi_sync_log
                WHERE status <> 'success'
                  AND completed_at >= NOW() - INTERVAL '24 hours'
                GROUP BY 1
                ORDER BY n DESC
                LIMIT 8
            """)
        )
        for idx, (err, n, last_at) in enumerate(r.fetchall()):
            # Stored provider errors carry a JSON body ("HTTP 424: {\"code_http\"...}").
            # The card only needs the human-readable prefix; the full payload is
            # already available in /data-admin/overview.
            short_err = (err or "").split("{", 1)[0].strip().rstrip(":") or "خطای نامشخص"
            issues.append({
                "id": f"sync:{idx}",
                "severity": "major" if int(n) >= 50 else "minor",
                "source": "BrsApi",
                "description": f"{int(n)} خطای سینک در ۲۴ ساعت گذشته — {short_err}",
                "affectedRecords": int(n),
                "detectedAt": last_at.isoformat() if last_at else "—",
            })

    order = {"critical": 0, "major": 1, "minor": 2}
    issues.sort(key=lambda i: order.get(i["severity"], 3))

    payload = {
        "timestamp": stamp,
        "metrics": metrics,
        "sources": sources,
        "issues": issues,
    }
    if cache_client is not None:
        with contextlib.suppress(Exception):
            import json as _json

            await cache_client.set(
                "data:health:v1",
                _json.dumps(payload, ensure_ascii=False),
                ex=30,
            )
    return ApiResponse[dict[str, Any]](success=True, data=payload)
