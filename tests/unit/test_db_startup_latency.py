"""Startup connects once and bounds the primary probe even on a loaded database."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from core import database


@pytest.mark.asyncio
async def test_startup_reuses_probed_pool(monkeypatch):
    monkeypatch.setattr(database, "engine", None)
    monkeypatch.setattr(database, "async_session_factory", None)
    monkeypatch.setattr(
        database.settings,
        "database_url",
        "postgresql+asyncpg://unit:unit@127.0.0.1:65432/temce_unit_test",
    )
    monkeypatch.setattr(database.settings, "database_replica_enabled", False)
    monkeypatch.setattr(database.settings, "database_auto_create_tables", False)
    pool = MagicMock()
    pool.dispose = AsyncMock()
    connect = MagicMock(return_value=pool)
    monkeypatch.setattr(database, "create_async_engine", connect)
    await database.init_database()
    assert connect.call_count == 1
    assert pool.begin.call_count == 1
    assert database.engine is pool


@pytest.mark.asyncio
async def test_replica_configuration_error_preserves_primary(monkeypatch):
    for name in ("engine", "async_session_factory", "replica_engine", "replica_session_factory"):
        monkeypatch.setattr(database, name, None)
    monkeypatch.setattr(
        database.settings,
        "database_url",
        "postgresql+asyncpg://unit:unit@127.0.0.1:65432/temce_unit_test",
    )
    monkeypatch.setattr(database.settings, "database_auto_create_tables", False)
    monkeypatch.setattr(database.settings, "database_replica_enabled", True)
    monkeypatch.setattr(database.settings, "database_replica_url", "invalid-replica-url")
    # This is a startup wiring test; probing the configured application DB here
    # would make the default unit suite mutate/observe a real service.
    monkeypatch.setattr(database, "_probe", AsyncMock(return_value=None))
    primary = MagicMock()
    primary.dispose = AsyncMock()
    create_engine = database.create_async_engine

    def connect(url, **kwargs):
        if url == database.settings.database_replica_url:
            return create_engine(url, **kwargs)
        return primary

    monkeypatch.setattr(database, "create_async_engine", connect)
    await database.init_database()

    assert database.engine is primary
    assert database.async_session_factory.kw["bind"] is primary
    assert database.replica_session_factory is None
    primary.dispose.assert_not_awaited()
