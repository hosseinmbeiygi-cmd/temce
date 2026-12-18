"""``PrometheusExporter.disable()``/``enable()`` gating contract.

Audit P1-1: ``_enabled`` was stored by ``disable()``/``enable()`` but never
read by any recording or rendering method, so disabling the exporter was a
silent no-op. These tests pin the intended contract:

1. While disabled, ``inc``/``set_gauge``/``observe`` record nothing.
2. While disabled, ``export_prometheus``/``export_text`` render nothing.
3. Re-enabling resumes recording and rendering normally.
4. ``reset()`` still clears state regardless of the enabled flag.
"""

from __future__ import annotations

from integrations.observability.prometheus_exporter import PrometheusExporter


class TestDisableGating:
    def test_inc_is_gated_while_disabled(self) -> None:
        exporter = PrometheusExporter()
        exporter.disable()
        exporter.inc("http_requests_total", {"method": "GET", "route": "/x"})
        assert exporter.export_prometheus() == ""
        assert exporter.export_text() == ""

    def test_set_gauge_and_observe_are_gated_while_disabled(self) -> None:
        exporter = PrometheusExporter()
        exporter.disable()
        exporter.set_gauge("http_request_in_flight", 5)
        exporter.observe("http_request_duration_seconds", 0.25, {"method": "GET", "route": "/x"})
        exporter.inc("http_responses_total", {"method": "GET", "route": "/x", "status": "200"})
        assert exporter.export_prometheus() == ""

    def test_preexisting_series_are_not_rendered_while_disabled(self) -> None:
        exporter = PrometheusExporter()
        exporter.inc("http_requests_total", {"method": "GET", "route": "/x"})
        exporter.disable()
        # Existing counters are retained but hidden while disabled.
        assert exporter.export_prometheus() == ""

    def test_reenable_resumes_recording_and_rendering(self) -> None:
        exporter = PrometheusExporter()
        exporter.inc("http_requests_total", {"method": "GET", "route": "/x"})
        exporter.disable()
        exporter.inc("http_requests_total", {"method": "GET", "route": "/x"})
        assert exporter.export_prometheus() == ""
        exporter.enable()
        exporter.inc("http_requests_total", {"method": "GET", "route": "/x"})
        text = exporter.export_prometheus()
        assert 'http_requests_total{method="GET",route="/x"} 2.0' in text

    def test_reset_clears_state_even_while_disabled(self) -> None:
        exporter = PrometheusExporter()
        exporter.inc("http_requests_total")
        exporter.disable()
        exporter.reset()
        exporter.enable()
        assert exporter.export_prometheus() == ""
