"""Alert-engine API — mounted under ``/alerts`` next to the threshold alerts.

Adding an instrument here starts identity verification, coverage checks, a baseline
analysis and continuous monitoring (``MonitorAlertInstrumentsJob``). Everything is
owner-scoped by the token's user id. Nothing in this surface places, changes or cancels
an order; positions exist only through entries the user records in the ledger.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.dependencies import current_user_id, get_current_user, get_db_session, get_tenant_context
from core.logging import get_logger
from schemas.common.responses import ApiResponse
from services.alert_engine import data as engine_data
from services.alert_engine.engine import AlertEngine, EngineError
from services.alert_engine.risk import LedgerError
from services.alert_engine.settings import SettingsError

logger = get_logger(__name__)

router = APIRouter()


class MonitorCreate(BaseModel):
    symbol: str = Field(min_length=1, max_length=60)


class LedgerEntryCreate(BaseModel):
    entry_type: str
    book: str = "actual"
    symbol: str | None = None
    quantity: float | None = None
    price_rial: float | None = None
    fees_toman: float = 0.0
    amount_toman: float | None = None
    executed_at: datetime | None = None
    note: str | None = Field(default=None, max_length=500)
    analysis_id: str | None = None


class SettingsUpdate(BaseModel):
    patch: dict[str, dict[str, Any]]
    confirm_loosening: bool = False
    note: str = Field(default="", max_length=500)


class SettingsRollback(BaseModel):
    version: int


class Acknowledge(BaseModel):
    notification_id: str | None = None


class BaleLink(BaseModel):
    chat_id: str = Field(default="", max_length=64)


def _fail(exc: Exception) -> ApiResponse:
    # EngineError/SettingsError/LedgerError messages are written in Persian *for the
    # user* (see engine.EngineError). `user_presentable` opts the frontend envelope
    # layer into surfacing this text instead of its generic "داده در دسترس نیست".
    return ApiResponse(success=False, error={"message": str(exc), "code": "engine_refused",
                                             "user_presentable": True})


def _engine(session: AsyncSession, context: Any) -> AlertEngine:
    return AlertEngine(session, tenant_id=getattr(context, "tenant_id", None))


@router.get("/monitors")
async def list_monitors(session: AsyncSession = Depends(get_db_session),
                        current_user: dict = Depends(get_current_user),
                        context: Any = Depends(get_tenant_context)) -> ApiResponse:
    items = await _engine(session, context).list_monitors(current_user_id(current_user))
    return ApiResponse(success=True, data={"items": items})


@router.post("/monitors")
async def add_monitor(req: MonitorCreate, session: AsyncSession = Depends(get_db_session),
                      current_user: dict = Depends(get_current_user),
                      context: Any = Depends(get_tenant_context)) -> ApiResponse:
    """Start monitoring a symbol.

    On first add, the seven market-data feeds the engine reads are refreshed in
    the background so a brand-new monitor is not rejected as «دادهٔ ناکافی»
    merely because its history/NAV/codal feeds were never fetched. The refresh
    is best-effort, time-bounded, and never blocks the API response (a slow
    BrsApi would otherwise drop the Next.js proxy connection).
    """
    from services.alert_engine import onboarding

    engine = _engine(session, context)
    user_id = current_user_id(current_user)
    try:
        # Save the monitor first (identity is verified inside activate), but
        # defer the baseline analysis until the data refresh has run.
        result = await engine.activate(user_id, req.symbol, analyze_first=False)
    except EngineError as exc:
        return _fail(exc)
    if result["created"]:
        # Persist the monitor before scheduling the task: a sync that hits a DB
        # error rolls its own transaction back, which would otherwise take the
        # freshly inserted monitor row with it.
        await session.commit()
        onboarding.schedule_refresh_and_analyze(
            result["monitor"]["id"], result["monitor"]["symbol"],
            category=result["monitor"].get("category"))
    return ApiResponse(success=True, data=result)


@router.get("/focus-status")
async def focus_status(session: AsyncSession = Depends(get_db_session),
                       current_user: dict = Depends(get_current_user),
                       context: Any = Depends(get_tenant_context)) -> ApiResponse:
    """Verified active focus scope with per-feed provenance and freshness."""
    from services.alert_engine.focus import status_items

    items = await status_items(session, user_id=current_user_id(current_user),
                               tenant_id=getattr(context,"tenant_id",None))
    return ApiResponse(success=True,data={"items":items})


@router.get("/monitors/{monitor_id}")
async def get_monitor(monitor_id: str, session: AsyncSession = Depends(get_db_session),
                      current_user: dict = Depends(get_current_user),
                      context: Any = Depends(get_tenant_context)) -> ApiResponse:
    try:
        return ApiResponse(success=True, data=await _engine(session, context).get_monitor(current_user_id(current_user), monitor_id))
    except EngineError as exc:
        return _fail(exc)


@router.post("/monitors/{monitor_id}/analyze")
async def analyze_monitor(monitor_id: str, refresh_data: bool = Query(True),
                          session: AsyncSession = Depends(get_db_session),
                          current_user: dict = Depends(get_current_user),
                          context: Any = Depends(get_tenant_context)) -> ApiResponse:
    """Re-analyse a monitor. By default all seven data feeds are refreshed first
    in the background; ``refresh_data=false`` keeps the old read-only behaviour.
    """
    from services.alert_engine import onboarding

    engine = _engine(session, context)
    user_id = current_user_id(current_user)
    try:
        monitor = await engine.get_monitor(user_id, monitor_id, history=1)  # ownership check
    except EngineError as exc:
        return _fail(exc)
    if refresh_data:
        await session.commit()  # protect the monitor if a sync rolls back its transaction
        onboarding.schedule_refresh_and_analyze(
            monitor_id, monitor["symbol"], category=monitor.get("category"))
    result = await engine.analyze(monitor_id, force=True)
    if result is None:
        return ApiResponse(success=False, error={"message": "این پایش هم‌اکنون در حال تحلیل است یا دیگر فعال نیست.",
                                                 "code": "engine_refused", "user_presentable": True})
    return ApiResponse(success=True, data={"result": result, "monitor": await engine.get_monitor(user_id, monitor_id),
                                           "data_refresh": "queued" if refresh_data else None})


@router.delete("/monitors/{monitor_id}")
async def remove_monitor(monitor_id: str, acknowledge_position: bool = Query(False),
                         session: AsyncSession = Depends(get_db_session),
                         current_user: dict = Depends(get_current_user),
                         context: Any = Depends(get_tenant_context)) -> ApiResponse:
    try:
        result = await _engine(session, context).remove(current_user_id(current_user), monitor_id,
                                                   acknowledge_position=acknowledge_position)
    except EngineError as exc:
        return _fail(exc)
    return ApiResponse(success=True, data=result)


@router.get("/engine/portfolio")
async def portfolio(session: AsyncSession = Depends(get_db_session),
                    current_user: dict = Depends(get_current_user),
                    context: Any = Depends(get_tenant_context)) -> ApiResponse:
    return ApiResponse(success=True, data=await _engine(session, context).portfolio_overview(current_user_id(current_user)))


@router.get("/engine/ledger")
async def ledger(session: AsyncSession = Depends(get_db_session),
                 current_user: dict = Depends(get_current_user),
                 context: Any = Depends(get_tenant_context)) -> ApiResponse:
    items = await _engine(session, context)._ledger(current_user_id(current_user))
    return ApiResponse(success=True, data={"items": list(reversed(items))})


@router.post("/engine/ledger")
async def add_ledger_entry(req: LedgerEntryCreate, session: AsyncSession = Depends(get_db_session),
                           current_user: dict = Depends(get_current_user),
                           context: Any = Depends(get_tenant_context)) -> ApiResponse:
    """Record a trade the user confirms was executed, or a deposit/withdrawal."""
    try:
        entry = await _engine(session, context).add_ledger_entry(current_user_id(current_user), req.model_dump())
    except LedgerError as exc:
        return _fail(exc)
    return ApiResponse(success=True, data=entry)


@router.get("/engine/settings")
async def get_settings(session: AsyncSession = Depends(get_db_session),
                       current_user: dict = Depends(get_current_user),
                       context: Any = Depends(get_tenant_context)) -> ApiResponse:
    engine = _engine(session, context)
    user_id = current_user_id(current_user)
    settings, version = await engine.get_settings(user_id)
    return ApiResponse(success=True, data={"version": version, "settings": settings.to_dict(),
                                           "history": await engine.settings_history(user_id),
                                           "note": "مقادیر اولیهٔ موقت برای ارزیابی کاغذی‌اند، نه استاندارد و نه تضمینِ سقف زیان."})


@router.put("/engine/settings")
async def update_settings(req: SettingsUpdate, session: AsyncSession = Depends(get_db_session),
                          current_user: dict = Depends(get_current_user),
                          context: Any = Depends(get_tenant_context)) -> ApiResponse:
    user_id = current_user_id(current_user)
    try:
        result = await _engine(session, context).update_settings(user_id, req.patch, approved_by=user_id,
                                                            confirm_loosening=req.confirm_loosening, note=req.note)
    except SettingsError as exc:
        return _fail(exc)
    return ApiResponse(success=True, data=result)


@router.post("/engine/settings/rollback")
async def rollback_settings(req: SettingsRollback, session: AsyncSession = Depends(get_db_session),
                            current_user: dict = Depends(get_current_user),
                            context: Any = Depends(get_tenant_context)) -> ApiResponse:
    user_id = current_user_id(current_user)
    try:
        result = await _engine(session, context).rollback_settings(user_id, req.version, approved_by=user_id)
    except (EngineError, SettingsError) as exc:
        return _fail(exc)
    return ApiResponse(success=True, data=result)


@router.get("/engine/notifications")
async def notifications(limit: int = Query(50, ge=1, le=200), unacknowledged_only: bool = Query(False),
                        since: datetime | None = Query(None), session: AsyncSession = Depends(get_db_session),
                        current_user: dict = Depends(get_current_user),
                        context: Any = Depends(get_tenant_context)) -> ApiResponse:
    engine = _engine(session, context)
    user_id = current_user_id(current_user)
    items = await engine.list_notifications(user_id, limit=limit,
                                            unacknowledged_only=unacknowledged_only, since=since)
    unread = await engine.count_unacknowledged(user_id)
    return ApiResponse(success=True, data={"items": items, "unacknowledged_count": unread})


@router.post("/engine/notifications/ack")
async def acknowledge(req: Acknowledge, session: AsyncSession = Depends(get_db_session),
                      current_user: dict = Depends(get_current_user),
                      context: Any = Depends(get_tenant_context)) -> ApiResponse:
    count = await _engine(session, context).acknowledge(current_user_id(current_user), req.notification_id)
    return ApiResponse(success=True, data={"acknowledged": count})


async def _deliver_test_notification(
    session: AsyncSession,
    *,
    user_id: str,
    tenant_id: str,
    notification_id: str | None,
    channel: Literal["telegram", "bale"],
    now: datetime,
) -> dict[str, Any] | None:
    if notification_id is None:
        return None

    from sqlalchemy import select

    from models.alert_engine import AlertNotificationModel
    from services.alert_engine import notifier

    await notifier.deliver_pending(
        session,
        now=now,
        user_id=user_id,
        tenant_id=tenant_id,
        notification_id=notification_id,
        channel=channel,
        max_attempts=1,
    )
    row = await session.scalar(
        select(AlertNotificationModel).where(
            AlertNotificationModel.id == notification_id,
            AlertNotificationModel.user_id == user_id,
            AlertNotificationModel.tenant_id == tenant_id,
        )
    )
    return notifier.to_dict(row) if row is not None else None


@router.post("/engine/notifications/test-telegram")
async def test_telegram(session: AsyncSession = Depends(get_db_session),
                        current_user: dict = Depends(get_current_user),
                        context: Any = Depends(get_tenant_context)) -> ApiResponse:
    """Send a connection-test message to the chat linked to this account and report the real outcome."""
    from datetime import UTC

    from services.alert_engine import notifier
    from services.alert_engine.settings import NotificationPrefs

    user_id = current_user_id(current_user)
    now = datetime.now(UTC)
    nid = await notifier.notify(session, user_id=user_id, tenant_id=context.tenant_id, severity="informational", event_type="telegram_test",
                                title="آزمایش اتصال تلگرام", body="اگر این پیام را می‌بینید، اتصال برقرار است.",
                                dedupe_key=f"telegram_test:{now.isoformat()}", now=now,
                                prefs=NotificationPrefs(telegram_enabled=True))
    result = await _deliver_test_notification(
        session, user_id=user_id, tenant_id=context.tenant_id, notification_id=nid, channel="telegram", now=now
    )
    outcome = (result or {}).get("telegram") or {}
    state = outcome.get("state")
    return ApiResponse(success=state == "accepted", data=result,
                       error=None if state == "accepted" else {"message": outcome.get("error") or "ارسال نشد",
                                                               "code": "telegram_test", "user_presentable": True})


@router.post("/engine/notifications/test-bale")
async def test_bale(session: AsyncSession = Depends(get_db_session),
                    current_user: dict = Depends(get_current_user),
                    context: Any = Depends(get_tenant_context)) -> ApiResponse:
    """Send a connection-test message to the Bale chat linked to this account."""
    from datetime import UTC

    from services.alert_engine import notifier
    from services.alert_engine.settings import NotificationPrefs

    user_id = current_user_id(current_user)
    now = datetime.now(UTC)
    nid = await notifier.notify(session, user_id=user_id, tenant_id=context.tenant_id, severity="informational", event_type="bale_test",
                                title="آزمایش اتصال بله", body="اگر این پیام را می‌بینید، اتصال برقرار است.",
                                dedupe_key=f"bale_test:{now.isoformat()}", now=now,
                                prefs=NotificationPrefs(bale_enabled=True))
    result = await _deliver_test_notification(
        session, user_id=user_id, tenant_id=context.tenant_id, notification_id=nid, channel="bale", now=now
    )
    outcome = (result or {}).get("bale") or {}
    state = outcome.get("state")
    return ApiResponse(success=state == "accepted", data=result,
                       error=None if state == "accepted" else {"message": outcome.get("error") or "ارسال نشد",
                                                               "code": "bale_test", "user_presentable": True})


@router.post("/engine/bale-link")
async def bale_link(req: BaleLink, session: AsyncSession = Depends(get_db_session),
                    current_user: dict = Depends(get_current_user),
                    context: Any = Depends(get_tenant_context)) -> ApiResponse:
    """Link (or clear) the Bale chat for the signed-in user.

    The chat id comes from messaging the user's Bale bot once (the Chat object's
    id in the resulting update). Owner-scoped like every other surface here.
    """
    import re as _re

    from sqlalchemy import text as _text

    user_id = current_user_id(current_user)
    chat_id = req.chat_id.strip()
    if chat_id and not _re.fullmatch(r"@[\w\d_]{3,64}|[-\d]{5,64}", chat_id):
        return ApiResponse(success=False, error={
            "message": "شناسهٔ چت نامعتبر است؛ عددی (مثل 123456789) یا @نام کانال باشد.",
            "code": "invalid_bale_chat", "user_presentable": True})
    await session.execute(_text("UPDATE users SET bale_chat_id = :c WHERE id = :u"),
                          {"c": chat_id or None, "u": user_id})
    await session.flush()
    return ApiResponse(success=True, data={"linked": bool(chat_id), "chat_id": chat_id})


@router.get("/engine/health")
async def health(session: AsyncSession = Depends(get_db_session),
                 current_user: dict = Depends(get_current_user),
                 context: Any = Depends(get_tenant_context)) -> ApiResponse:
    return ApiResponse(success=True, data=await _engine(session, context).health(current_user_id(current_user)))


@router.get("/engine/support-matrix")
async def support_matrix(current_user: dict = Depends(get_current_user)) -> ApiResponse:
    items = [{"category": key, "label": engine_data.CATEGORY_LABELS[key], **value}
             for key, value in engine_data.SUPPORT_MATRIX.items()]
    return ApiResponse(success=True, data={"items": items})
