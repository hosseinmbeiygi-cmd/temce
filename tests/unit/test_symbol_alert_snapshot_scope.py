from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_latest_symbol_snapshot_is_scoped_to_owner() -> None:
    from app.alert_hub.repository import _find_latest_snapshot

    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: None)))

    await _find_latest_snapshot(session, "فملی", user_id="user-a")

    statement = session.execute.await_args.args[0]
    rendered = str(statement)
    assert "symbol_assessment_snapshots.user_id" in rendered
    assert "symbol_assessment_snapshots.symbol" in rendered


@pytest.mark.asyncio
async def test_latest_symbol_snapshot_can_scope_legacy_compatible_tenant() -> None:
    from app.alert_hub.repository import _find_latest_snapshot

    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: None)))

    await _find_latest_snapshot(session, "فملی", user_id="user-a", tenant_id="tenant-a")

    assert "symbol_assessment_snapshots.tenant_id" in str(session.execute.await_args.args[0])


@pytest.mark.asyncio
async def test_latest_symbol_snapshot_without_owner_is_rejected() -> None:
    from app.alert_hub.repository import _find_latest_snapshot

    session = SimpleNamespace(execute=AsyncMock())

    with pytest.raises(TypeError):
        await _find_latest_snapshot(session, "فملی")

