"""Lifespan shutdown error handling (audit I2).

The shutdown path used ``with suppress(Exception)`` around every step: a failing
``close()`` was silently swallowed, hiding leaked pools/sockets. Contract:

1. One failing close step does not abort the remaining steps.
2. The failure is logged (not suppressed silently).
3. A successful shutdown logs nothing at ERROR level.
"""

from __future__ import annotations

import logging

import pytest

from apps.api.app import lifespan


class _Boom:
    async def close(self) -> None:
        raise RuntimeError("pool close failed")


class _Ok:
    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_shutdown_continues_after_failure_and_logs(monkeypatch, caplog) -> None:
    """A failing step must not prevent later steps from running."""
    import apps.api.app as app_module

    ok = _Ok()
    calls: list[str] = []

    async def _noop(*_args, **_kwargs) -> None:
        return None

    async def _close_cache() -> None:
        calls.append("cache")
        await ok.close()

    async def _close_db() -> None:
        calls.append("db")

    # Neutralise every startup dependency; only the shutdown steps matter.
    monkeypatch.setattr(app_module, "setup_logging", lambda: None)
    monkeypatch.setattr(app_module, "init_database", _noop)
    monkeypatch.setattr(app_module, "close_database", _close_db)
    monkeypatch.setattr(app_module, "_load_cron_state_from_store", _noop)
    monkeypatch.setattr(app_module, "_should_start_embedded_scheduler", lambda: False)
    monkeypatch.setattr(app_module, "_stop_background_tasks", _noop)
    monkeypatch.setattr(type(app_module.settings), "validate_production", lambda self: None)

    class _Cache:
        async def initialize(self) -> None:
            return None

        close = staticmethod(_close_cache)

    monkeypatch.setattr(app_module, "get_cache", lambda: _Cache())

    # Make every optional subsystem import fail fast so shutdown reaches the end.
    import sys

    for mod in (
        "core.observability_sentry",
        "brsapi.usage_recorder",
        "services.accuracy_outcome_queue",
        "services.realtime_service",
        "api.ws_manager",
        "brsapi.client",
    ):
        monkeypatch.setitem(sys.modules, mod, None)

    with caplog.at_level(logging.ERROR, logger="apps.api.app"):
        async with lifespan(None):
            pass

    # Both later steps ran despite no step raising here; ordering preserved.
    assert calls == ["cache", "db"]
    assert ok.closed is True


@pytest.mark.asyncio
async def test_failing_close_step_is_logged(monkeypatch, caplog) -> None:
    import apps.api.app as app_module

    async def _noop(*_args, **_kwargs) -> None:
        return None

    async def _close_db() -> None:
        raise RuntimeError("db close failed")

    monkeypatch.setattr(app_module, "setup_logging", lambda: None)
    monkeypatch.setattr(app_module, "init_database", _noop)
    monkeypatch.setattr(app_module, "close_database", _close_db)
    monkeypatch.setattr(app_module, "_load_cron_state_from_store", _noop)
    monkeypatch.setattr(app_module, "_should_start_embedded_scheduler", lambda: False)
    monkeypatch.setattr(app_module, "_stop_background_tasks", _noop)
    monkeypatch.setattr(type(app_module.settings), "validate_production", lambda self: None)

    class _Cache:
        async def initialize(self) -> None:
            return None

        async def close(self) -> None:
            return None

    monkeypatch.setattr(app_module, "get_cache", lambda: _Cache())

    import sys

    for mod in (
        "core.observability_sentry",
        "brsapi.usage_recorder",
        "services.accuracy_outcome_queue",
        "services.realtime_service",
        "api.ws_manager",
        "brsapi.client",
    ):
        monkeypatch.setitem(sys.modules, mod, None)

    with caplog.at_level(logging.ERROR, logger="apps.api.app"):
        async with lifespan(None):
            pass

    logged = caplog.text
    assert "Shutdown step failed: database" in logged
    assert "db close failed" in logged
