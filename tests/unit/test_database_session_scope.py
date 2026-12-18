"""Session-scope lifecycle: commit on success, rollback on every failure path.

FastAPI dependencies used to forward ``core.database.get_session`` with
``async for``. Closing the outer generator throws ``GeneratorExit`` into the
outer frame only; the handler exception never reaches the inner generator, so
its rollback branch never ran and an open transaction leaked back to the pool.
These tests pin the replacement contract.
"""

from __future__ import annotations

import pytest
from sqlalchemy import String, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from apps.api.dependencies import get_db_session
from core import database as db
from core.config import settings


class _ScopeBase(DeclarativeBase):
    pass


class _Widget(_ScopeBase):
    __tablename__ = "session_scope_widgets"

    id: Mapped[str] = mapped_column(String(20), primary_key=True)
    name: Mapped[str] = mapped_column(String(50))


@pytest.fixture
async def scope_factory(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'scope.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(_ScopeBase.metadata.create_all)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(db, "async_session_factory", factory)
    monkeypatch.setattr(db, "replica_session_factory", None)
    yield factory
    await engine.dispose()


async def _count(factory) -> int:
    async with factory() as session:
        return (await session.execute(select(func.count()).select_from(_Widget))).scalar_one()


async def test_session_scope_commits_on_success(scope_factory) -> None:
    async with db.session_scope() as session:
        session.add(_Widget(id="w1", name="one"))
        await session.flush()

    assert await _count(scope_factory) == 1


async def test_session_scope_rolls_back_handler_exception(scope_factory) -> None:
    with pytest.raises(RuntimeError, match="handler boom"):
        async with db.session_scope() as session:
            session.add(_Widget(id="w1", name="one"))
            await session.flush()
            raise RuntimeError("handler boom")

    assert await _count(scope_factory) == 0


async def test_readonly_scope_marks_session_and_skips_commit(scope_factory) -> None:
    async with db.session_scope(readonly=True) as session:
        assert session.info[db.READONLY_FLAG] is True
        # The guard rejects the write at flush time, before it can reach a replica.
        session.add(_Widget(id="w1", name="forbidden"))
        with pytest.raises(RuntimeError, match="read-only"):
            await session.flush()

    assert await _count(scope_factory) == 0


async def test_get_session_rolls_back_when_consumer_abandons_it(scope_factory) -> None:
    generator = db.get_session()
    session = await generator.__anext__()
    session.add(_Widget(id="w1", name="abandoned"))
    await session.flush()

    await generator.aclose()

    assert await _count(scope_factory) == 0


async def test_fastapi_dependency_rolls_back_on_handler_error(scope_factory) -> None:
    generator = get_db_session()
    session = await generator.__anext__()
    session.add(_Widget(id="w1", name="failed request"))
    await session.flush()

    with pytest.raises(RuntimeError, match="route failed"):
        await generator.athrow(RuntimeError("route failed"))

    assert await _count(scope_factory) == 0


async def test_fastapi_dependency_commits_on_normal_exit(scope_factory) -> None:
    generator = get_db_session()
    session = await generator.__anext__()
    session.add(_Widget(id="w1", name="ok"))
    await session.flush()

    with pytest.raises(StopAsyncIteration):
        await generator.__anext__()

    assert await _count(scope_factory) == 1


def test_pool_config_bounds_wait_and_recycles_connections() -> None:
    config = db._get_pool_config("postgresql+asyncpg://user:pass@localhost:5432/temce")

    assert config["pool_timeout"] == settings.database_pool_timeout
    assert config["pool_recycle"] == settings.database_pool_recycle
    assert config["pool_pre_ping"] is True
    assert config["pool_use_lifo"] is True


def test_sqlite_pool_config_stays_nullpool() -> None:
    from sqlalchemy import NullPool

    assert db._get_pool_config("sqlite+aiosqlite:///tmp.db")["poolclass"] is NullPool
