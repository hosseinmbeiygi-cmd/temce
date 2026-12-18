"""Repeated initialization keeps the same pool and session factory."""

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from core import database


@pytest.mark.asyncio
async def test_repeated_init_keeps_the_ready_pool(monkeypatch):
    for name in ("engine", "async_session_factory", "replica_engine", "replica_session_factory"):
        monkeypatch.setattr(database, name, None)
    monkeypatch.setattr(database.settings, "database_url", "postgresql://test@localhost/test")
    monkeypatch.setattr(database.settings, "database_auto_create_tables", False)
    monkeypatch.setattr(database.settings, "database_replica_enabled", False)
    pool = create_async_engine("sqlite+aiosqlite://")
    monkeypatch.setattr(database, "create_async_engine", lambda *args, **kwargs: pool)
    try:
        await database.init_database()
        factory = database.async_session_factory
        await database.init_database()
        assert database.engine is pool
        assert factory is not None and database.async_session_factory is factory
    finally:
        await database.close_database()
