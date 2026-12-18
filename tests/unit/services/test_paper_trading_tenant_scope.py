from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.paper_trading_service import PaperTradingService


def _session() -> MagicMock:
    session = MagicMock(spec=AsyncSession)
    count = MagicMock(scalar=MagicMock(return_value=0))
    rows = MagicMock(scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[]))))
    session.execute = AsyncMock(side_effect=[count, rows])
    return session


@pytest.mark.asyncio
async def test_paper_trade_queries_are_scoped_to_tenant_and_owner() -> None:
    session = _session()
    service = PaperTradingService(session=session, tenant_id="tenant-a")

    result = await service.list_trades(user_id="user-a")

    assert result.success is True
    statements = [str(call.args[0]) for call in session.execute.await_args_list]
    assert all("paper_trades.tenant_id" in statement for statement in statements)
    assert all("paper_trades.user_id" in statement for statement in statements)
