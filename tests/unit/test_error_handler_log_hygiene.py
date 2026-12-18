"""Error-handler log hygiene (audit I3).

``generic_error_handler`` logged the raw ``str(exc)``. Provider/driver text can
carry connection strings or credentials, and unlike the HTTP body (which is
already sanitized by ``safe_error_message``) the log line was not.

Contract pinned here:

1. In production, the logged message must be the sanitized generic text.
2. The exception *type* is still logged (diagnosis without payload leakage).
3. The full traceback stays at DEBUG level only.
4. In development the raw text is still logged (debugging unchanged).
5. The HTTP body never carries dev-only fields in production.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from apps.api import error_handlers
from apps.api.error_handlers import generic_error_handler
from core.config import settings


class _LeakyError(Exception):
    pass


class _State:
    trace_id = "trace-abc"


class _URL:
    path = "/boom"


class _Request:
    method = "GET"
    url = _URL()
    state = _State()


@pytest.fixture
def _prod(monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")


def _logged(mock_logger: MagicMock) -> str:
    parts: list[str] = []
    for call in mock_logger.error.call_args_list:
        parts.append(str(call.args[0]) % call.args[1:] if len(call.args) > 1 else str(call.args[0]))
    return "\n".join(parts)


@pytest.mark.asyncio
async def test_generic_handler_logs_sanitized_text_in_production(_prod, monkeypatch) -> None:
    mock_logger = MagicMock()
    monkeypatch.setattr(error_handlers, "logger", mock_logger)

    exc = _LeakyError("postgres://user:sup3rsecret@db:5432/prod")
    response = await generic_error_handler(_Request(), exc)

    body = response.body.decode()
    assert '"Internal server error"' in body
    assert "sup3rsecret" not in body

    logged = _logged(mock_logger)
    assert "sup3rsecret" not in logged
    assert "postgres://" not in logged
    # Type is retained for diagnosis.
    assert "_LeakyError" in logged


@pytest.mark.asyncio
async def test_generic_handler_logs_raw_text_in_development(monkeypatch) -> None:
    monkeypatch.setattr(settings, "environment", "development")
    mock_logger = MagicMock()
    monkeypatch.setattr(error_handlers, "logger", mock_logger)

    await generic_error_handler(_Request(), _LeakyError("debug detail"))

    assert "debug detail" in _logged(mock_logger)


@pytest.mark.asyncio
async def test_traceback_is_debug_only(_prod, monkeypatch) -> None:
    mock_logger = MagicMock()
    monkeypatch.setattr(error_handlers, "logger", mock_logger)

    await generic_error_handler(_Request(), _LeakyError("x"))

    debug_text = " ".join(str(c.args[0]) for c in mock_logger.debug.call_args_list)
    assert "Traceback" in debug_text
    assert "Traceback" not in _logged(mock_logger)


@pytest.mark.asyncio
async def test_handler_returns_generic_body_and_trace_header(_prod) -> None:
    response = await generic_error_handler(_Request(), _LeakyError("secret"))

    body = response.body.decode()
    assert '"success":false' in body
    assert '"INTERNAL_ERROR"' in body
    assert "exception" not in body  # dev-only field must not leak in prod
    assert response.headers.get("X-Trace-Id") == "trace-abc"
