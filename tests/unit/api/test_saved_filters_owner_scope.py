from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


def _existing_filter() -> SimpleNamespace:
    return SimpleNamespace(
        id=7,
        name="old",
        description=None,
        filters_json="[]",
        logic="and",
        sort_by="smc_score",
        sort_order="desc",
        market=None,
        min_score=0.0,
        is_default=False,
        usage_count=0,
        last_used_at=None,
        created_at=datetime.now(UTC).replace(tzinfo=None),
    )


class _SessionContext:
    def __init__(self, *results: object) -> None:
        self.session = MagicMock()
        self.session.execute = AsyncMock(side_effect=list(results))
        self.session.commit = AsyncMock()

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, exc_type, exc, tb):
        return False


async def _session_generator(session):
    yield session


def _tenant_context():
    from apps.api.dependencies import TenantContext

    return TenantContext(tenant_id="tenant-a", subject_id="user-a", roles=frozenset({"member"}))


def test_saved_filter_scope_does_not_adopt_null_tenant_rows() -> None:
    from apps.api.endpoints.saved_filters import SavedFilter, _owner_scope

    statement = str(_owner_scope(SavedFilter, user_id="user-a", tenant_id="tenant-a"))

    assert "saved_filters.user_id" in statement
    assert "saved_filters.tenant_id" in statement
    assert "saved_filters.tenant_id IS NULL" not in statement


@pytest.mark.asyncio
async def test_update_saved_filter_keeps_owner_on_write_and_refetch(monkeypatch) -> None:
    from apps.api.endpoints import saved_filters

    existing = _existing_filter()
    context = _SessionContext(
        SimpleNamespace(scalar_one_or_none=lambda: existing),
        SimpleNamespace(),
        SimpleNamespace(scalar_one=lambda: existing),
    )
    monkeypatch.setattr(saved_filters, "get_session", lambda: _session_generator(context.session))

    await saved_filters.update_saved_filter(
        7,
        saved_filters.SavedFilterUpdate(name="new"),
        context=_tenant_context(),
    )

    write = context.session.execute.await_args_list[1].args[0]
    refetch = context.session.execute.await_args_list[2].args[0]
    assert "saved_filters.user_id" in str(write)
    assert "saved_filters.tenant_id" in str(write)
    assert "saved_filters.user_id" in str(refetch)
    assert "saved_filters.tenant_id" in str(refetch)


@pytest.mark.asyncio
async def test_use_saved_filter_keeps_owner_on_increment(monkeypatch) -> None:
    from apps.api.endpoints import saved_filters

    context = _SessionContext(
        SimpleNamespace(scalar_one_or_none=lambda: _existing_filter()),
        SimpleNamespace(),
    )
    monkeypatch.setattr(saved_filters, "get_session", lambda: _session_generator(context.session))

    await saved_filters.use_saved_filter(7, context=_tenant_context())

    write = context.session.execute.await_args_list[1].args[0]
    assert "saved_filters.user_id" in str(write)


@pytest.mark.asyncio
async def test_delete_saved_filter_keeps_owner_on_delete(monkeypatch) -> None:
    from apps.api.endpoints import saved_filters

    context = _SessionContext(
        SimpleNamespace(scalar_one_or_none=lambda: _existing_filter()),
        SimpleNamespace(),
    )
    monkeypatch.setattr(saved_filters, "get_session", lambda: _session_generator(context.session))

    await saved_filters.delete_saved_filter(7, context=_tenant_context())

    delete_statement = context.session.execute.await_args_list[1].args[0]
    assert "saved_filters.user_id" in str(delete_statement)
