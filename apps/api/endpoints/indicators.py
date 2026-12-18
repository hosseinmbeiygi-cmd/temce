from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends

from apps.api.dependencies import get_analytics_service, get_replica_analytics_service
from schemas.common.responses import ApiResponse
from services.analytics_service import AnalyticsService

router = APIRouter()


@router.post("/{instrument_id}/{name}", summary="Create indicator", description="Create a technical indicator for an instrument")
async def create_indicator(
    instrument_id: str,
    name: str,
    body: dict[str, Any] = Body(...),
    service: AnalyticsService = Depends(get_analytics_service),
) -> ApiResponse[Any]:
    # ``name`` is authoritative in the URL.  Older clients also included it
    # in the JSON body, which caused Python's duplicate-keyword TypeError.
    payload = dict(body)
    payload.pop("name", None)
    payload.pop("instrument_id", None)
    # The public API calls this object ``params``; the domain entity calls it
    # ``parameters``.  Translate at the endpoint boundary instead of leaking
    # transport naming into the domain constructor.
    if "params" in payload and "parameters" not in payload:
        payload["parameters"] = payload.pop("params")
    result = await service.create(instrument_id=instrument_id, name=name, **payload)
    return ApiResponse[Any](
        success=result.success,
        data=result.value,
        error={"message": result.error} if not result.success and result.error else None,
    )


@router.get("/{instrument_id}/{name}", summary="Get indicator", description="Get a technical indicator value for an instrument")
async def get_indicator(
    instrument_id: str,
    name: str,
    timeframe: str = "1d",
    service: AnalyticsService = Depends(get_replica_analytics_service),
) -> ApiResponse[Any]:
    result = await service.get_indicator(instrument_id, name, timeframe)
    return ApiResponse[Any](success=result.success, data=result.value)
