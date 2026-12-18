"""Prometheus metrics collection for the API.

Provides a process-wide ``PrometheusExporter`` singleton plus a middleware
that records HTTP request counters and latency histograms. The ``/metrics``
route in ``apps/api/app.py`` renders ``export_text()`` in the Prometheus text
exposition format.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

from core.config import settings as app_settings
from core.logging import get_logger
from integrations.observability.prometheus_exporter import PrometheusExporter

logger = get_logger(__name__)

_exporter: PrometheusExporter | None = None


def get_prometheus_exporter() -> PrometheusExporter:
    """Return the process-wide PrometheusExporter singleton.

    Delegates to the shared exporter in ``integrations.observability`` so the
    HTTP middleware and the alert-pipeline metrics (audit F10) land in the
    same ``/metrics`` output.
    """
    from integrations.observability.prometheus_exporter import get_shared_exporter

    return get_shared_exporter()


class MetricsMiddleware(BaseHTTPMiddleware):
    """Record request counts + latency histograms into the exporter.

    Every request increments ``http_requests_total`` (labelled by method and
    route) and observes ``http_request_duration_seconds``. Exceptions are
    re-raised so outer error handling still applies.
    """

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        exporter = get_prometheus_exporter()
        skip = request.url.path == app_settings.metrics_path
        in_flight_key = "http_request_in_flight"
        if not skip:
            exporter.set_gauge(in_flight_key, exporter.gauge(in_flight_key) + 1.0)
        start = time.monotonic()
        try:
            response = await call_next(request)
        except asyncio.CancelledError:
            # Cancellation derives from BaseException, so a plain ``except
            # Exception`` leaked one in-flight unit per client disconnect.
            # Release the gauge, then re-raise to preserve task semantics.
            if not skip:
                exporter.set_gauge(in_flight_key, exporter.gauge(in_flight_key) - 1.0)
            raise
        except Exception:
            if not skip:
                exporter.set_gauge(in_flight_key, exporter.gauge(in_flight_key) - 1.0)
                route = self._route_template(request)
                exporter.inc("http_request_errors_total", labels={"method": request.method, "route": route})
                await _count_news_error(route)
            raise
        if skip:
            return response

        exporter.set_gauge(in_flight_key, exporter.gauge(in_flight_key) - 1.0)
        # Routing has run inside call_next: prefer the matched template (bounded
        # cardinality) and collapse unmatched paths into one series.
        route_path = self._route_template(request)
        exporter.inc("http_requests_total", labels={"method": request.method, "route": route_path})
        exporter.observe(
            "http_request_duration_seconds",
            time.monotonic() - start,
            labels={"method": request.method, "route": route_path},
        )
        exporter.inc(
            "http_responses_total",
            labels={"method": request.method, "route": route_path, "status": str(response.status_code)},
        )
        await _count_news_error(route_path, response.status_code)
        return response

    @staticmethod
    def _route_template(request: Request) -> str:
        route = request.scope.get("route")
        path = getattr(route, "path", None)
        return str(path) if path else "<unmatched>"


async def _count_news_error(route_path: str, status_code: int = 500) -> None:
    """Feed the news read-path canary's HTTP error-rate tripwire.

    Default 500 covers the unhandled-exception path (no response object
    exists). Best-effort: the canary counters must never break serving.
    """
    try:
        from core.news_read_canary import record_http_outcome

        await record_http_outcome(route_path, status_code)
    except Exception:  # noqa: BLE001 — monitoring must never break serving
        logger.debug("news read-path http accounting failed", exc_info=True)
