from __future__ import annotations

import pytest

from apps.api.endpoints.options_frontend import option_signals


@pytest.mark.asyncio
async def test_guarded_signals_require_a_market_chain() -> None:
    response = await option_signals(guarded=True, underlying=None, ime_commodity=None)

    assert response.success is True
    assert response.data["signals"] == []
    assert response.data["liquidity_source"] == "none"
    assert response.data["status"] == "no_entry"
    assert response.data["reason"] == "market_chain_required"

