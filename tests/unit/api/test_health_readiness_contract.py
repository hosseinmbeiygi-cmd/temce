from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def test_migration_head_parser_does_not_import_migration_modules(tmp_path):
    from apps.api.endpoints.health import _migration_heads_from_files

    first = tmp_path / "0001_first.py"
    second = tmp_path / "0002_second.py"
    first.write_text('revision = "0001"\ndown_revision = None\n', encoding="utf-8")
    second.write_text('revision = "0002"\ndown_revision = "0001"\n', encoding="utf-8")

    assert _migration_heads_from_files((first, second)) == ("0002",)


def test_migration_head_parser_supports_typed_revision_declarations(tmp_path):
    from apps.api.endpoints.health import _migration_heads_from_files

    first = tmp_path / "0001_typed.py"
    second = tmp_path / "0002_typed.py"
    first.write_text('revision: str = "0001"\ndown_revision: str | None = None\n', encoding="utf-8")
    second.write_text('revision: str = "0002"\ndown_revision: str | None = "0001"\n', encoding="utf-8")

    assert _migration_heads_from_files((first, second)) == ("0002",)


def _db_factory(*, execute_error: Exception | None = None, revision: str = "0152"):
    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=execute_error,
        return_value=SimpleNamespace(scalar_one_or_none=lambda: revision),
    )
    context = AsyncMock()
    context.__aenter__ = AsyncMock(return_value=session)
    context.__aexit__ = AsyncMock(return_value=False)
    factory = MagicMock(return_value=context)
    return factory


def _payload(response):
    return json.loads(response.body)


@pytest.mark.asyncio
async def test_readiness_returns_503_when_database_is_unavailable(caplog: pytest.LogCaptureFixture) -> None:
    from apps.api.endpoints.health import readiness

    cache = MagicMock(is_connected=True, ping=AsyncMock(return_value=True))
    with patch(
        "core.database.async_session_factory",
        _db_factory(execute_error=RuntimeError("private database detail")),
    ), patch("core.cache.get_cache", return_value=cache), patch(
        "apps.api.endpoints.health.logger"
    ) as logger:
        response = await readiness()

    body = _payload(response)
    assert response.status_code == 503
    assert body["success"] is False
    assert body["data"]["status"] == "not_ready"
    assert body["data"]["checks"]["database"] == {
        "status": "error",
        "detail": "database unavailable",
    }
    assert "private database detail" not in json.dumps(body)
    assert "private database detail" not in caplog.text
    logger.exception.assert_not_called()
    logger.warning.assert_called_once_with("Readiness database check failed: %s", "RuntimeError")


@pytest.mark.asyncio
async def test_readiness_returns_503_when_redis_is_unavailable() -> None:
    from apps.api.endpoints.health import readiness

    cache = MagicMock(is_connected=True, ping=AsyncMock(return_value=False))
    with patch("core.database.async_session_factory", _db_factory()), patch(
        "core.cache.get_cache", return_value=cache
    ):
        response = await readiness()

    body = _payload(response)
    assert response.status_code == 503
    assert body["success"] is False
    assert body["data"]["checks"]["redis"] == {
        "status": "error",
        "detail": "redis unavailable",
    }


@pytest.mark.asyncio
async def test_readiness_returns_503_when_schema_is_behind_migration_head() -> None:
    from apps.api.endpoints.health import readiness

    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            SimpleNamespace(),
            SimpleNamespace(scalar_one_or_none=lambda: "0140"),
        ]
    )
    context = AsyncMock()
    context.__aenter__ = AsyncMock(return_value=session)
    context.__aexit__ = AsyncMock(return_value=False)
    factory = MagicMock(return_value=context)
    cache = MagicMock(is_connected=True, ping=AsyncMock(return_value=True))
    with patch("core.database.async_session_factory", factory), patch(
        "core.cache.get_cache", return_value=cache
    ), patch(
        "apps.api.endpoints.health._expected_migration_heads",
        return_value=("0151",),
        create=True,
    ):
        response = await readiness()

    body = _payload(response)
    assert response.status_code == 503
    assert body["success"] is False
    assert body["data"]["checks"]["schema"] == {
        "status": "error",
        "detail": "schema migration mismatch",
    }


@pytest.mark.asyncio
async def test_readiness_returns_503_when_live_brsapi_budget_backend_is_unavailable() -> None:
    from apps.api.endpoints.health import readiness

    cache = MagicMock(is_connected=True, ping=AsyncMock(return_value=True))
    governor = MagicMock(
        stats=AsyncMock(
            return_value={"governor": {"backend": "memory"}},
        )
    )
    with patch("core.database.async_session_factory", _db_factory(revision="0151")), patch(
        "core.cache.get_cache", return_value=cache
    ), patch(
        "apps.api.endpoints.health._expected_migration_heads", return_value=("0151",)
    ), patch("brsapi.config.settings.enabled", True), patch(
        "brsapi.budget.get_budget_governor", return_value=governor
    ):
        response = await readiness()

    body = _payload(response)
    assert response.status_code == 503
    assert body["data"]["checks"]["brsapi_budget"] == {
        "status": "error",
        "detail": "persistent budget backend unavailable",
    }


@pytest.mark.asyncio
async def test_liveness_does_not_probe_external_dependencies() -> None:
    from apps.api.endpoints.health import liveness

    with patch("core.database.async_session_factory", side_effect=AssertionError), patch(
        "core.cache.get_cache", side_effect=AssertionError
    ):
        response = await liveness()

    assert response.success is True
    assert response.data == {"status": "alive"}
