from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from apps.api.dependencies import (
    current_user_id,
    get_current_user,
    get_portfolio_service,
    get_tenant_context,
    owned_scope,
)
from core.logging import get_logger
from product_platform.tenancy.context import TenantContext
from schemas.api.portfolios import PortfolioCreate, PortfolioListResponse, PortfolioResponse
from schemas.common.responses import ApiResponse
from services.portfolio_service import PortfolioService

logger = get_logger(__name__)

router = APIRouter()

@router.get("/", summary="List portfolios", response_model=ApiResponse[PortfolioListResponse])
async def list_portfolios(
    current_user: dict = Depends(get_current_user),
    context: TenantContext = Depends(get_tenant_context),
    service: PortfolioService = Depends(get_portfolio_service),
) -> ApiResponse[PortfolioListResponse]:
    owner_id = owned_scope(current_user)
    result = await service.list_portfolios(owner_id=owner_id, tenant_id=context.tenant_id)
    data = (
        PortfolioListResponse(items=[PortfolioResponse.model_validate(i) for i in result.value])
        if result.success and result.value is not None
        else None
    )
    return ApiResponse[PortfolioListResponse](
        success=result.success,
        data=data,
        error={"message": result.error} if not result.success and result.error else None,
    )

@router.post("/", summary="Create portfolio", response_model=ApiResponse[PortfolioResponse])
async def create_portfolio(
    body: PortfolioCreate,
    current_user: dict = Depends(get_current_user),
    context: TenantContext = Depends(get_tenant_context),
    service: PortfolioService = Depends(get_portfolio_service),
) -> ApiResponse[PortfolioResponse]:
    result = await service.create_portfolio(
        name=body.name,
        owner_id=current_user_id(current_user),
        description=body.description,
        initial_capital=body.initial_capital,
        currency=body.currency,
        tenant_id=context.tenant_id,
    )
    data = PortfolioResponse.model_validate(result.value) if result.success and result.value else None
    return ApiResponse[PortfolioResponse](
        success=result.success,
        data=data,
        error={"message": result.error} if not result.success and result.error else None,
    )

@router.get("/{portfolio_id}", summary="Get portfolio details")
async def get_portfolio(
    portfolio_id: str,
    current_user: dict = Depends(get_current_user),
    context: TenantContext = Depends(get_tenant_context),
    service: PortfolioService = Depends(get_portfolio_service),
) -> ApiResponse[dict[str, Any]]:
    owner_id = owned_scope(current_user)
    result = await service.get_portfolio(
        portfolio_id, owner_id=owner_id, tenant_id=context.tenant_id
    )
    return ApiResponse[dict[str, Any]](
        success=result.success,
        data=result.value if result.success else None,
        error={"message": result.error} if not result.success and result.error else None,
    )
