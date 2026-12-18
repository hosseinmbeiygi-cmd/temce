from __future__ import annotations

from typing import Any

from core.database import AsyncSession
from core.result import Result
from repositories.portfolio_repository import PortfolioRepository


class PortfolioService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = PortfolioRepository(session)

    async def get_portfolio(
        self,
        portfolio_id: str,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> Result[dict[str, Any]]:
        # ``owner_id=None`` keeps the historical unscoped read for admins.
        if owner_id is None and tenant_id is None:
            res = await self.repo.get(portfolio_id)
        elif owner_id is None:
            res = await self.repo.get_owned(portfolio_id, owner_id=None, tenant_id=tenant_id)
        else:
            if tenant_id is None:
                # Preserve compatibility with legacy repository doubles and
                # pre-tenant callers while keeping the new path strict when a
                # tenant context is present.
                res = await self.repo.get_owned(portfolio_id, owner_id=owner_id)
            else:
                res = await self.repo.get_owned(portfolio_id, owner_id=owner_id, tenant_id=tenant_id)
        if not res.success:
            return Result.fail(res.error or "portfolio unavailable")

        portfolio = res.unwrap()
        if tenant_id is None:
            positions_res = await self.repo.get_positions(portfolio_id)
        else:
            positions_res = await self.repo.get_positions(portfolio_id, tenant_id=tenant_id)

        return Result.ok({
            "id": portfolio.id,
            "name": portfolio.name,
            "description": portfolio.description,
            "initial_capital": portfolio.initial_capital,
            "current_value": portfolio.current_capital,
            "currency": portfolio.currency,
            "positions": positions_res.value if positions_res.success else [],
        })

    async def list_portfolios(
        self, owner_id: str | None = None, tenant_id: str | None = None
    ) -> Result[list[dict[str, Any]]]:
        if owner_id is None and tenant_id is None:
            res = await self.repo.list()
        elif owner_id is None:
            res = await self.repo.list_owned(owner_id=None, tenant_id=tenant_id)
        else:
            if tenant_id is None:
                res = await self.repo.list_owned(owner_id=owner_id)
            else:
                res = await self.repo.list_owned(owner_id=owner_id, tenant_id=tenant_id)
        if not res.success:
            return Result.fail(res.error or "portfolios unavailable")

        return Result.ok([
            {
                "id": p.id,
                "name": p.name,
                "current_value": p.current_capital,
                "total_return_pct": 0.0, # Simplified for now
            }
            for p in res.unwrap().items
        ])

    async def create_portfolio(
        self, name: str, owner_id: str = "", tenant_id: str | None = None, **kwargs: Any
    ) -> Result[dict[str, Any]]:
        from core.ids import new_id
        from domain.portfolios.portfolio import Portfolio

        portfolio = Portfolio(
            id=new_id("port"),
            name=name,
            owner_id=owner_id,
            tenant_id=tenant_id,
            description=kwargs.get("description", ""),
            initial_capital=kwargs.get("initial_capital", 0.0),
            currency=kwargs.get("currency", "IRR"),
        )

        res = await self.repo.save(portfolio)
        if not res.success:
            return Result.fail(res.error or "portfolio save failed")

        return Result.ok({"id": portfolio.id, "name": portfolio.name})
