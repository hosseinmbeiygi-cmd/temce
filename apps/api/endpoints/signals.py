from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query

from apps.api.dependencies import get_signal_service
from core.logging import get_logger
from core.result import PaginatedResult
from schemas.common.responses import ApiResponse
from services.signal_service import SignalService

logger = get_logger(__name__)

router = APIRouter()


@router.get("", summary="List signals", description="List all trading signals")
async def list_all_signals(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1),
    service: SignalService = Depends(get_signal_service),
) -> ApiResponse[PaginatedResult[dict[str, Any]]]:
    try:
        result = await service.list(instrument_id=None, page=page, page_size=page_size)
        return ApiResponse[PaginatedResult[dict[str, Any]]](success=result.success, data=result.value)
    except Exception as exc:
        logger.exception("Signal list failed")
        return ApiResponse[PaginatedResult[dict[str, Any]]](
            success=False,
            data=PaginatedResult(items=[], total=0, page=page, page_size=page_size, total_pages=1),
            error={"message": str(exc)},
        )


@router.post("/{instrument_id}", summary="Create signal", description="Create a new trading signal for an instrument")
async def create_signal(
    instrument_id: str,
    body: dict[str, Any] = Body(...),
    service: SignalService = Depends(get_signal_service),
) -> ApiResponse[Any]:
    try:
        payload = dict(body)
        signal_type = payload.pop("signal_type", None)
        if signal_type is None:
            signal_type = payload.pop("signal", None)
            signal_type = {
                "buy": "bullish",
                "sell": "bearish",
                "hold": "neutral",
            }.get(str(signal_type).lower(), signal_type)
        if not signal_type:
            return ApiResponse[Any](
                success=False,
                data=None,
                error={"message": "signal_type is required"},
            )

        # ``strength`` was the historical client name for confidence.  Keep
        # it readable while passing only domain-supported fields downstream.
        if "confidence" not in payload and "strength" in payload:
            payload["confidence"] = payload.pop("strength")
        else:
            payload.pop("strength", None)
        payload.pop("instrument_id", None)
        allowed = {
            "score",
            "confidence",
            "symbol",
            "source",
            "strategy",
            "timeframe",
            "date",
            "time",
            "description",
            "extra",
        }
        payload = {key: value for key, value in payload.items() if key in allowed}
        result = await service.create(
            instrument_id=instrument_id,
            signal_type=signal_type,
            **payload,
        )
        return ApiResponse[Any](
            success=result.success,
            data=result.value,
            error={"message": result.error} if not result.success and result.error else None,
        )
    except Exception as exc:
        logger.exception("Signal create failed for %s", instrument_id)
        return ApiResponse[dict[str, Any]](
            success=False,
            data=None,
            error={"message": str(exc)},
        )


@router.get("/{instrument_id}/latest", summary="Latest signal", description="Get the latest signal for an instrument")
async def get_latest_signal(
    instrument_id: str,
    service: SignalService = Depends(get_signal_service),
) -> ApiResponse[Any]:
    try:
        result = await service.get_latest_by_identifier(instrument_id)
        return ApiResponse[Any](success=result.success, data=result.value)
    except Exception as exc:
        logger.exception("Signal get_latest failed for %s", instrument_id)
        return ApiResponse[dict[str, Any]](success=False, data=None, error={"message": str(exc)})


@router.get("/{instrument_id}", summary="List signals by instrument", description="List signals for a specific instrument")
async def list_signals(
    instrument_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1),
    service: SignalService = Depends(get_signal_service),
    ) -> ApiResponse[PaginatedResult[dict[str, Any]]]:
        try:
            result = await service.list_by_identifier(instrument_id, page, page_size)
            return ApiResponse[PaginatedResult[dict[str, Any]]](success=result.success, data=result.value)
        except Exception as exc:
            logger.exception("Signal list failed for %s", instrument_id)
            return ApiResponse[PaginatedResult[dict[str, Any]]](
                success=False,
                data=PaginatedResult(items=[], total=0, page=page, page_size=page_size, total_pages=1),
                error={"message": str(exc)},
            )
