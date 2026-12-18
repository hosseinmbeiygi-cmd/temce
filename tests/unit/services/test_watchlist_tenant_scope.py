"""Tenant isolation regression tests for the personal watchlist."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from services.watchlist_service import WatchlistService


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                CREATE TABLE watchlist (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol VARCHAR(50) NOT NULL,
                    name VARCHAR(200) DEFAULT '',
                    note TEXT DEFAULT '',
                    sort_order INTEGER DEFAULT 0,
                    user_id VARCHAR(100),
                    tenant_id VARCHAR(50),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (tenant_id, user_id, symbol)
                )
                """
            )
        )
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    async with factory() as s:
        yield s
    await engine.dispose()


async def test_same_user_in_different_tenants_has_isolated_watchlists(
    session: AsyncSession,
) -> None:
    tenant_a = WatchlistService(session, tenant_id="tenant-a")
    tenant_b = WatchlistService(session, tenant_id="tenant-b")

    assert (await tenant_a.add_symbol("فولاد", user_id="same-user")).success
    assert (await tenant_b.add_symbol("شپنا", user_id="same-user")).success

    a_rows = await tenant_a.list_items(user_id="same-user")
    b_rows = await tenant_b.list_items(user_id="same-user")

    assert [row["symbol"] for row in a_rows.value or []] == ["فولاد"]
    assert [row["symbol"] for row in b_rows.value or []] == ["شپنا"]


async def test_tenant_remove_cannot_delete_another_tenants_symbol(
    session: AsyncSession,
) -> None:
    tenant_a = WatchlistService(session, tenant_id="tenant-a")
    tenant_b = WatchlistService(session, tenant_id="tenant-b")

    assert (await tenant_a.add_symbol("فولاد", user_id="same-user")).success
    assert (await tenant_b.add_symbol("فولاد", user_id="same-user")).success

    removed = await tenant_b.remove_symbol("فولاد", user_id="same-user")
    assert removed.success

    a_rows = await tenant_a.list_items(user_id="same-user")
    assert [row["symbol"] for row in a_rows.value or []] == ["فولاد"]


async def test_watchlist_tenant_migration_is_additive_and_preserves_legacy_rows() -> None:
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "migrations/versions/0176_watchlist_tenant_scope.py"
    source = path.read_text(encoding="utf-8")
    assert 'revision = "0176_watchlist_tenant_scope"' in source
    assert 'down_revision = "0175_alert_equity_tenant_scope"' in source
    assert "ADD COLUMN IF NOT EXISTS tenant_id" in source
    assert "tenant_id IS NULL" in source
    assert "DROP TABLE" not in source.upper()
