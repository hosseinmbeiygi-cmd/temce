from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


def test_private_signal_with_null_tenant_is_not_visible_to_active_tenant() -> None:
    from repositories.signal_repository import _visible

    assert _visible(
        SimpleNamespace(owner_id="user-a", tenant_id=None),
        "user-a",
        "tenant-a",
    ) is False


def test_signal_db_scope_does_not_adopt_null_tenant_rows() -> None:
    from repositories.signal_repository import _SignalDbRepo

    statement = str(_SignalDbRepo._scope("user-a", "tenant-a"))

    assert "signals.tenant_id" in statement
    assert "signals.tenant_id IS NULL" not in statement
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from apps.api.dependencies import get_signal_service
from core.result import Result
from domain.analytics.signal import Signal
from domain.common.enum_types import SignalType
from models.signal import SignalModel
from repositories.signal_repository import SignalRepository
from services.signal_service import SignalService


def _signal(
    signal_id: str,
    *,
    owner_id: str | None,
    created_at: datetime,
    instrument_id: str = "inst-1",
) -> Signal:
    return Signal(
        id=signal_id,
        instrument_id=instrument_id,
        signal_type=SignalType.BULLISH,
        symbol="فولاد",
        source="test",
        created_at=created_at,
        owner_id=owner_id,
    )


async def _session() -> tuple[object, AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(SignalModel.__table__.create)
    return engine, AsyncSession(engine, expire_on_commit=False)


@pytest.mark.asyncio
async def test_signal_repository_exposes_shared_and_own_rows_only() -> None:
    engine, session = await _session()
    try:
        repo = SignalRepository(session)
        await repo.save(_signal("shared", owner_id=None, created_at=datetime(2026, 1, 1)))
        await repo.save(_signal("owner-a", owner_id="user-a", created_at=datetime(2026, 1, 2)))
        await repo.save(_signal("owner-b", owner_id="user-b", created_at=datetime(2026, 1, 3)))

        result_a = await repo.list(owner_id="user-a")
        result_b = await repo.list(owner_id="user-b")

        assert result_a.success and result_b.success
        assert {row.id for row in result_a.value.items} == {"shared", "owner-a"}
        assert {row.id for row in result_b.value.items} == {"shared", "owner-b"}

        assert (await repo.get("owner-b", owner_id="user-a")).success is False
        assert (await repo.get_latest("inst-1", owner_id="user-a")).value.id == "owner-a"
        by_symbol = await repo.get_by_symbol("فولاد", owner_id="user-a")
        assert by_symbol.success
        assert {row.id for row in by_symbol.value.items} == {"shared", "owner-a"}
        assert (await repo.delete("shared", owner_id="user-a")).success is False
        assert (await repo.delete("owner-b", owner_id="user-a")).success is False
    finally:
        await session.close()
        await engine.dispose()


@pytest.mark.asyncio
async def test_signal_service_sets_server_scope_and_rejects_forged_scope() -> None:
    repository = SignalRepository()
    repository.save = AsyncMock(return_value=Result.ok(None))
    service = SignalService(signal_repo=repository, owner_id="user-a", tenant_id="tenant-a")

    result = await service.create(
        "inst-1",
        SignalType.BULLISH,
        owner_id="user-b",
        tenant_id="tenant-b",
    )

    assert result.success
    saved = repository.save.await_args.args[0]
    assert saved.owner_id == "user-a"
    assert saved.tenant_id == "tenant-a"


def test_signal_scope_migration_is_additive_and_does_not_guess_legacy_owners() -> None:
    migration = Path(__file__).parents[3] / "migrations" / "versions" / "0170_signal_owner_scope.py"
    source = migration.read_text(encoding="utf-8")

    assert 'revision = "0170"' in source
    assert 'down_revision = "0169"' in source
    assert "ADD COLUMN IF NOT EXISTS owner_id" in source
    assert "ADD COLUMN IF NOT EXISTS tenant_id" in source
    assert "DROP COLUMN IF EXISTS owner_id" in source
    assert "DROP COLUMN IF EXISTS tenant_id" in source
    assert "UPDATE signals" not in source
    assert "DELETE FROM signals" not in source


def test_api_signal_service_scope_is_derived_from_authenticated_user() -> None:
    from product_platform.tenancy.context import TenantContext

    service = get_signal_service(
        object(),
        {"sub": "user-a", "tenant_id": "forged-claim"},
        TenantContext("tenant-from-membership", "user-a"),
    )

    assert service.owner_id == "user-a"
    assert service.tenant_id == "tenant-from-membership"
