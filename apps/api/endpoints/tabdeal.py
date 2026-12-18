"""
Tabdeal exchange API endpoints.

Provides CRUD and sync operations for orders, trades, account, and markets
via the Tabdeal crypto exchange integration.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.dependencies import (
    current_user_id,
    get_current_user,
    get_db_session,
    get_tenant_context,
    require_roles,
)
from apps.api.error_handlers import safe_error_message
from core.config import settings
from core.logging import get_logger
from schemas.common.responses import ApiResponse
from tabdeal.client import TabdealClient
from tabdeal.service import TabdealService

router = APIRouter()
logger = get_logger(__name__)

# The /live/* routes below are raw passthroughs to a SINGLE exchange account held
# in settings (see _get_client). Tenant context only proves membership, so without
# an admin gate every authenticated user in every tenant could read the operator's
# real balances, positions, open orders and trade history. Same pattern as
# apps/api/endpoints/paper_trading.py:28.
_require_admin = require_roles("admin")


def _get_client() -> TabdealClient:
    """Create a Tabdeal client from environment settings.

    Raises when credentials are unset instead of returning a client that issues
    unsigned requests: a missing key must be an explicit configuration error, not
    a silent upstream 401 that the caller cannot distinguish from an empty account.
    """
    api_key = getattr(settings, "tabdeal_api_key", "")
    api_secret = getattr(settings, "tabdeal_api_secret", "")
    if not api_key or not api_secret:
        raise RuntimeError(
            "Tabdeal credentials are not configured (TABDEAL_API_KEY / TABDEAL_API_SECRET); "
            "live exchange routes are unavailable"
        )
    return TabdealClient(api_key=api_key, api_secret=api_secret)


def _get_service(
    session: AsyncSession,
    current_user: dict[str, Any] | None = None,
    context: Any | None = None,
) -> TabdealService:
    owner_id = current_user_id(current_user) if current_user is not None else None
    tenant_id = getattr(context, "tenant_id", None)
    return TabdealService(
        session=session,
        client=_get_client(),
        owner_id=owner_id,
        tenant_id=tenant_id,
    )


# ═══════════════════════════════════════════════════════════════
#  PUBLIC — Market Data (no auth required)
# ═══════════════════════════════════════════════════════════════


@router.get("/ping", summary="Tabdeal server ping")
async def tabdeal_ping() -> ApiResponse[dict[str, Any]]:
    client = _get_client()
    try:
        data = await client.ping()
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal ping failed")
        return ApiResponse(success=False, data={}, error={"message": safe_error_message(exc)})
    finally:
        await client.close()


@router.get("/time", summary="Tabdeal server time")
async def tabdeal_time() -> ApiResponse[dict[str, Any]]:
    client = _get_client()
    try:
        data = await client.server_time()
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal server time failed")
        return ApiResponse(success=False, data={}, error={"message": safe_error_message(exc)})
    finally:
        await client.close()


@router.get("/markets", summary="Tabdeal exchange info")
async def tabdeal_markets(
    symbol: str | None = Query(None),
    session: AsyncSession = Depends(get_db_session),
) -> ApiResponse[list[dict[str, Any]]]:
    """Return cached market info from DB. Call /sync/markets first."""
    svc = _get_service(session)
    try:
        data = await svc.get_markets(status="TRADING", is_spot=True)
        if symbol:
            data = [m for m in data if m.get("symbol") == symbol or m.get("tabdeal_symbol") == symbol]
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal markets query failed")
        return ApiResponse(success=False, data=[], error={"message": safe_error_message(exc)})


@router.get("/depth/{symbol}", summary="Tabdeal order book")
async def tabdeal_depth(symbol: str, limit: int = Query(100, ge=1, le=5000)) -> ApiResponse[dict[str, Any]]:
    client = _get_client()
    try:
        data = await client.depth(symbol=symbol, limit=limit)
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal depth query failed")
        return ApiResponse(success=False, data={}, error={"message": safe_error_message(exc)})
    finally:
        await client.close()


@router.get("/trades/{symbol}", summary="Tabdeal public trades")
async def tabdeal_public_trades(symbol: str, limit: int = Query(50, ge=1, le=1000)) -> ApiResponse[list[Any]]:
    client = _get_client()
    try:
        data = await client.trades(symbol=symbol, limit=limit)
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal public trades failed")
        return ApiResponse(success=False, data=[], error={"message": safe_error_message(exc)})
    finally:
        await client.close()


# ═══════════════════════════════════════════════════════════════
#  SYNC — Push Tabdeal data into local DB
# ═══════════════════════════════════════════════════════════════


@router.post("/sync/markets", summary="Sync Tabdeal market info to DB")
async def sync_tabdeal_markets(session: AsyncSession = Depends(get_db_session)) -> ApiResponse[dict[str, Any]]:
    svc = _get_service(session)
    try:
        count = await svc.sync_markets()
        return ApiResponse(success=True, data={"synced_markets": count})
    except Exception as exc:
        logger.exception("Tabdeal sync markets failed")
        return ApiResponse(success=False, data={}, error={"message": safe_error_message(exc)})
    finally:
        await svc.client.close()


@router.post("/sync/orders", summary="Sync Tabdeal spot orders to DB")
async def sync_tabdeal_orders(
    symbol: str | None = Query(None),
    limit: int = Query(100, ge=1, le=1000),
    session: AsyncSession = Depends(get_db_session),
    current_user: dict[str, Any] = Depends(get_current_user),
    context=Depends(get_tenant_context),
) -> ApiResponse[dict[str, Any]]:
    svc = _get_service(session, current_user, context)
    try:
        count = await svc.sync_spot_orders(symbol=symbol, limit=limit)
        return ApiResponse(success=True, data={"synced_orders": count})
    except Exception as exc:
        logger.exception("Tabdeal sync orders failed")
        return ApiResponse(success=False, data={}, error={"message": safe_error_message(exc)})
    finally:
        await svc.client.close()


@router.post("/sync/trades", summary="Sync Tabdeal spot trades to DB")
async def sync_tabdeal_trades(
    symbol: str = Query(...),
    start_time: int | None = Query(None),
    end_time: int | None = Query(None),
    session: AsyncSession = Depends(get_db_session),
    current_user: dict[str, Any] = Depends(get_current_user),
    context=Depends(get_tenant_context),
) -> ApiResponse[dict[str, Any]]:
    svc = _get_service(session, current_user, context)
    try:
        count = await svc.sync_spot_trades(symbol=symbol, start_time=start_time, end_time=end_time)
        return ApiResponse(success=True, data={"synced_trades": count})
    except Exception as exc:
        logger.exception("Tabdeal sync trades failed")
        return ApiResponse(success=False, data={}, error={"message": safe_error_message(exc)})
    finally:
        await svc.client.close()


@router.post("/sync/account", summary="Sync Tabdeal account to DB")
async def sync_tabdeal_account(
    session: AsyncSession = Depends(get_db_session),
    current_user: dict[str, Any] = Depends(get_current_user),
    context=Depends(get_tenant_context),
) -> ApiResponse[dict[str, Any]]:
    svc = _get_service(session, current_user, context)
    try:
        data = await svc.sync_account()
        return ApiResponse(success=True, data={"status": "synced", "balances": len(data.get("balances", []))})
    except Exception as exc:
        logger.exception("Tabdeal sync account failed")
        return ApiResponse(success=False, data={}, error={"message": safe_error_message(exc)})
    finally:
        await svc.client.close()


@router.post("/sync/fapi-orders", summary="Sync Tabdeal futures orders to DB")
async def sync_tabdeal_fapi_orders(
    symbol: str | None = Query(None),
    limit: int = Query(100, ge=1, le=1000),
    session: AsyncSession = Depends(get_db_session),
    current_user: dict[str, Any] = Depends(get_current_user),
    context=Depends(get_tenant_context),
) -> ApiResponse[dict[str, Any]]:
    svc = _get_service(session, current_user, context)
    try:
        count = await svc.sync_fapi_orders(symbol=symbol, limit=limit)
        return ApiResponse(success=True, data={"synced_orders": count})
    except Exception as exc:
        logger.exception("Tabdeal sync fapi orders failed")
        return ApiResponse(success=False, data={}, error={"message": safe_error_message(exc)})
    finally:
        await svc.client.close()


# ═══════════════════════════════════════════════════════════════
#  READ — Query local DB
# ═══════════════════════════════════════════════════════════════


@router.get("/orders", summary="Tabdeal orders from DB")
async def get_tabdeal_orders(
    symbol: str | None = Query(None),
    status: str | None = Query(None),
    is_spot: bool = Query(True),
    limit: int = Query(100, ge=1, le=1000),
    session: AsyncSession = Depends(get_db_session),
    current_user: dict[str, Any] = Depends(get_current_user),
    context=Depends(get_tenant_context),
) -> ApiResponse[list[dict[str, Any]]]:
    svc = _get_service(session, current_user, context)
    try:
        data = await svc.get_orders(symbol=symbol, status=status, is_spot=is_spot, limit=limit)
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal get orders failed")
        return ApiResponse(success=False, data=[], error={"message": safe_error_message(exc)})


@router.get("/trades", summary="Tabdeal trades from DB")
async def get_tabdeal_trades(
    symbol: str | None = Query(None),
    is_spot: bool = Query(True),
    limit: int = Query(100, ge=1, le=1000),
    session: AsyncSession = Depends(get_db_session),
    current_user: dict[str, Any] = Depends(get_current_user),
    context=Depends(get_tenant_context),
) -> ApiResponse[list[dict[str, Any]]]:
    svc = _get_service(session, current_user, context)
    try:
        data = await svc.get_trades(symbol=symbol, is_spot=is_spot, limit=limit)
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal get trades failed")
        return ApiResponse(success=False, data=[], error={"message": safe_error_message(exc)})


@router.get("/account", summary="Tabdeal account snapshot from DB")
async def get_tabdeal_account(
    session: AsyncSession = Depends(get_db_session),
    current_user: dict[str, Any] = Depends(get_current_user),
    context=Depends(get_tenant_context),
) -> ApiResponse[dict[str, Any] | None]:
    svc = _get_service(session, current_user, context)
    try:
        data = await svc.get_account_snapshot()
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal get account failed")
        return ApiResponse(success=False, data=None, error={"message": safe_error_message(exc)})


@router.get("/balances", summary="Tabdeal balances from DB")
async def get_tabdeal_balances(
    session: AsyncSession = Depends(get_db_session),
    current_user: dict[str, Any] = Depends(get_current_user),
    context=Depends(get_tenant_context),
) -> ApiResponse[list[dict[str, Any]]]:
    svc = _get_service(session, current_user, context)
    try:
        data = await svc.get_balances()
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal get balances failed")
        return ApiResponse(success=False, data=[], error={"message": safe_error_message(exc)})


# ═══════════════════════════════════════════════════════════════
#  LIVE — Direct Tabdeal API calls (passthrough)
# ═══════════════════════════════════════════════════════════════


@router.get("/live/account", summary="Live Tabdeal account (passthrough)")
async def live_tabdeal_account(
    current_user: dict[str, Any] = Depends(get_current_user),
    context=Depends(get_tenant_context),
    _admin: dict[str, Any] = Depends(_require_admin),
) -> ApiResponse[dict[str, Any]]:
    client = _get_client()
    try:
        data = await client.account()
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal live account failed")
        return ApiResponse(success=False, data={}, error={"message": safe_error_message(exc)})
    finally:
        await client.close()


@router.get("/live/open-orders", summary="Live Tabdeal open orders")
async def live_tabdeal_open_orders(
    symbol: str | None = Query(None),
    current_user: dict[str, Any] = Depends(get_current_user),
    context=Depends(get_tenant_context),
    _admin: dict[str, Any] = Depends(_require_admin),
) -> ApiResponse[list[Any]]:
    client = _get_client()
    try:
        data = await client.get_open_orders(symbol=symbol)
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal live open orders failed")
        return ApiResponse(success=False, data=[], error={"message": safe_error_message(exc)})
    finally:
        await client.close()


@router.get("/live/my-trades", summary="Live Tabdeal my trades")
async def live_tabdeal_my_trades(
    symbol: str = Query(...),
    start_time: int | None = Query(None),
    end_time: int | None = Query(None),
    limit: int = Query(50, ge=1, le=1000),
    current_user: dict[str, Any] = Depends(get_current_user),
    context=Depends(get_tenant_context),
    _admin: dict[str, Any] = Depends(_require_admin),
) -> ApiResponse[list[Any]]:
    client = _get_client()
    try:
        data = await client.my_trades(symbol=symbol, start_time=start_time, end_time=end_time, limit=limit)
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal live my trades failed")
        return ApiResponse(success=False, data=[], error={"message": safe_error_message(exc)})
    finally:
        await client.close()


@router.get("/live/fapi/positions", summary="Live Tabdeal futures positions")
async def live_tabdeal_fapi_positions(
    symbol: str | None = Query(None),
    current_user: dict[str, Any] = Depends(get_current_user),
    context=Depends(get_tenant_context),
    _admin: dict[str, Any] = Depends(_require_admin),
) -> ApiResponse[list[Any]]:
    client = _get_client()
    try:
        data = await client.fapi_position_risk(symbol=symbol)
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal live fapi positions failed")
        return ApiResponse(success=False, data=[], error={"message": safe_error_message(exc)})
    finally:
        await client.close()


@router.get("/live/fapi/account", summary="Live Tabdeal futures account")
async def live_tabdeal_fapi_account(
    current_user: dict[str, Any] = Depends(get_current_user),
    context=Depends(get_tenant_context),
    _admin: dict[str, Any] = Depends(_require_admin),
) -> ApiResponse[dict[str, Any]]:
    client = _get_client()
    try:
        data = await client.fapi_account()
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal live fapi account failed")
        return ApiResponse(success=False, data={}, error={"message": safe_error_message(exc)})
    finally:
        await client.close()


@router.get("/live/fapi/balance", summary="Live Tabdeal futures balance")
async def live_tabdeal_fapi_balance(
    current_user: dict[str, Any] = Depends(get_current_user),
    context=Depends(get_tenant_context),
    _admin: dict[str, Any] = Depends(_require_admin),
) -> ApiResponse[list[Any]]:
    client = _get_client()
    try:
        data = await client.fapi_balance()
        return ApiResponse(success=True, data=data)
    except Exception as exc:
        logger.exception("Tabdeal live fapi balance failed")
        return ApiResponse(success=False, data=[], error={"message": safe_error_message(exc)})
    finally:
        await client.close()
