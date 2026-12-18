"""``MetricsMiddleware`` in-flight gauge accounting under cancellation.

Audit P1-2: the middleware only handled ``Exception``. ``asyncio.CancelledError``
derives from ``BaseException`` in Python 3.11+, so a client disconnect that
cancels the request task skipped the decrement entirely and
``http_request_in_flight`` grew without bound.

These tests pin:

1. A cancelled request decrements the in-flight gauge back to zero.
2. ``CancelledError`` is re-raised (never swallowed) so upstream task
   cancellation semantics are preserved.
3. The normal (non-cancelled) path is unchanged.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from httpx import ASGITransport, AsyncClient

from apps.api.metrics import MetricsMiddleware, get_prometheus_exporter


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(MetricsMiddleware)

    @app.get("/boom")
    async def boom() -> dict[str, bool]:
        raise asyncio.CancelledError()

    @app.get("/ok")
    async def ok() -> PlainTextResponse:
        return PlainTextResponse("ok")

    return app


@pytest.mark.asyncio
async def test_cancelled_request_releases_in_flight_gauge() -> None:
    exporter = get_prometheus_exporter()
    exporter.reset()
    exporter.enable()

    transport = ASGITransport(app=_app(), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Starlette's exception middleware turns the handler's CancelledError
        # into a 500 response; the contract under test is that the in-flight
        # gauge is released either way (pre-fix it leaked +1 permanently).
        await client.get("/boom")

    await asyncio.sleep(0)
    assert exporter.gauge("http_request_in_flight") == 0.0


@pytest.mark.asyncio
async def test_cancelled_error_is_reraised_not_swallowed() -> None:
    """``TimingMiddleware.dispatch`` must re-raise CancelledError, not absorb it."""
    from apps.api.middleware import TimingMiddleware

    class _Request:
        method = "GET"
        url = type("U", (), {"path": "/cancel"})()
        state = type("S", (), {"trace_id": "t"})()

    middleware = TimingMiddleware(app=None)

    async def _raising_call_next(_request: object) -> None:
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await middleware.dispatch(_Request(), _raising_call_next)


@pytest.mark.asyncio
async def test_normal_request_still_accounted() -> None:
    exporter = get_prometheus_exporter()
    exporter.reset()
    exporter.enable()

    transport = ASGITransport(app=_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/ok")
    assert response.status_code == 200
    assert exporter.gauge("http_request_in_flight") == 0.0
    assert any(
        line.startswith('http_requests_total{method="GET",route="/ok"}')
        for line in exporter.export_prometheus().splitlines()
    )
