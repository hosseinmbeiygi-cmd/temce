from __future__ import annotations

from hashlib import blake2b

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.dependencies import (
    current_user_id,
    get_current_user,
    get_db_session,
    get_tenant_context,
    owned_scope,
)
from core.logging import get_logger
from schemas.api.alerts import AlertCreate, AlertUpdate, SignalAlertCreate
from schemas.common.responses import ApiResponse
from services.alert_service import AlertService

logger = get_logger(__name__)

router = APIRouter()

# Per-user cap on stored alerts (audit F6, 2026-11-28). Per-IP request rate limiting
# already exists (120/min via RateLimitMiddleware); this caps the *stored* count so
# one account cannot build an unbounded notification fan-out. Production PostgreSQL
# creation serializes writers in the same tenant/user scope.
ALERTS_PER_USER_CAP = 200


def alert_cap_reached(total: int, cap: int = ALERTS_PER_USER_CAP) -> bool:
    """True when an authoritative count is at or above the cap."""
    return total >= cap


async def _check_alert_cap(
    session: AsyncSession, svc: AlertService, user_id: str, tenant_id: str | None,
) -> ApiResponse | None:
    try:
        # The request uses one transaction through count, insert, and commit. At
        # PostgreSQL READ COMMITTED a waiter sees the preceding writer's commit.
        if session.get_bind().dialect.name == "postgresql":
            scope = f"temce:alert-cap\0{tenant_id or ''}\0{user_id}".encode()
            key = int.from_bytes(blake2b(scope, digest_size=8).digest(), "big", signed=True)
            await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
        total = await svc.count_alerts(user_id)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Alert creation temporarily unavailable") from exc
    if total < 0:
        raise HTTPException(status_code=503, detail="Alert creation temporarily unavailable")
    if alert_cap_reached(total):
        return ApiResponse(success=False, error={
            "message": f"حداکثر {ALERTS_PER_USER_CAP} هشدار می‌توانید داشته باشید؛ ابتدا هشدارهای قدیمی‌تر را حذف کنید.",
            "code": "alert_cap",
            "user_presentable": True,
        })
    return None


def _service(session: AsyncSession, context: object) -> AlertService:
    tenant_id = getattr(context, "tenant_id", None)
    if tenant_id:
        return AlertService(session, tenant_id=tenant_id)
    # Direct unit callers that do not resolve FastAPI dependencies retain the
    # legacy constructor; runtime requests always resolve tenant context.
    return AlertService(session)


@router.get("")
@router.get("/")
async def list_alerts(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    session: AsyncSession = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
    context=Depends(get_tenant_context),
) -> ApiResponse:
    svc = _service(session, context)
    result = await svc.list_alerts(page, page_size, user_id=owned_scope(current_user))
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, data=result.value)


@router.post("")
@router.post("/")
async def create_alert(
    req: AlertCreate,
    session: AsyncSession = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
    context=Depends(get_tenant_context),
) -> ApiResponse:
    svc = _service(session, context)
    user_id = current_user_id(current_user)
    cap_error = await _check_alert_cap(session, svc, user_id, getattr(context, "tenant_id", None))
    if cap_error is not None:
        return cap_error
    # Best-effort existence check (audit F7): an unknown symbol is still created, but
    # the response flags it so the UI can warn that it may never evaluate.
    symbol_resolvable = await svc.symbol_known(req.symbol)
    result = await svc.create_alert(
        user_id=user_id,
        instrument_id=req.instrument_id,
        symbol=req.symbol,
        alert_type=req.alert_type,
        condition=req.condition,
        channels=req.channels,
        description=req.description,
        signal_id=req.signal_id,
        market=req.market,
        timeframe=req.timeframe,
        enabled=req.enabled,
    )
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    data = result.value
    if isinstance(data, dict):
        data["symbol_resolvable"] = symbol_resolvable
    return ApiResponse(success=True, data=data)


@router.post("/from-signal")
async def create_signal_alert(
    req: SignalAlertCreate,
    session: AsyncSession = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
    context=Depends(get_tenant_context),
) -> ApiResponse:
    """One-click: user bought/follows a signal -> subscribe to TP/SL notifications."""
    svc = _service(session, context)
    user_id = current_user_id(current_user)
    cap_error = await _check_alert_cap(session, svc, user_id, getattr(context, "tenant_id", None))
    if cap_error is not None:
        return cap_error
    result = await svc.create_signal_alert(
        user_id=user_id,
        signal_id=req.signal_id,
        channels=req.channels,
        description=req.description,
    )
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, data=result.value)


@router.put("/{alert_id}")
async def update_alert(
    alert_id: str,
    req: AlertUpdate,
    session: AsyncSession = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
    context=Depends(get_tenant_context),
) -> ApiResponse:
    svc = _service(session, context)
    result = await svc.update_alert(
        alert_id=alert_id,
        user_id=owned_scope(current_user),
        condition=req.condition,
        channels=req.channels,
        enabled=req.enabled,
        description=req.description,
    )
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, data=result.value)


@router.delete("/{alert_id}")
async def delete_alert(
    alert_id: str,
    session: AsyncSession = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
    context=Depends(get_tenant_context),
) -> ApiResponse:
    svc = _service(session, context)
    result = await svc.delete_alert(alert_id, owned_scope(current_user))
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, message="Alert deleted")


@router.get("/{alert_id}/history")
async def get_alert_history(
    alert_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    session: AsyncSession = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
    context=Depends(get_tenant_context),
) -> ApiResponse:
    svc = _service(session, context)
    result = await svc.get_alert_history(alert_id, page, page_size, user_id=owned_scope(current_user))
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, data=result.value)
