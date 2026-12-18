from __future__ import annotations

import pytest
from fastapi.routing import APIRoute


def _route(path: str, method: str) -> APIRoute:
    from apps.api.endpoints.signal_insights import router

    for route in router.routes:
        if isinstance(route, APIRoute) and route.path == path and method in route.methods:
            return route
    raise AssertionError(f"missing {method} {path}")


def test_walk_forward_is_metered_and_has_queue_status_routes() -> None:
    route = _route("/walk-forward", "GET")
    names = {getattr(dep.call, "__name__", "") for dep in route.dependant.dependencies}
    assert {"require_capability", "require_quota"} <= names
    assert _route("/jobs/{job_id}", "GET")
    assert _route("/jobs/{job_id}/cancel", "POST")


def test_job_runs_carry_optional_owner_and_tenant_scope() -> None:
    from models.job_run import JobRunModel

    assert JobRunModel.__table__.c.owner_id.nullable is True
    assert JobRunModel.__table__.c.tenant_id.nullable is True


@pytest.mark.asyncio
async def test_saas_backtest_queues_instead_of_running_inline(monkeypatch) -> None:
    from apps.api.endpoints import signal_insights
    from product_platform.tenancy.context import TenantContext

    monkeypatch.setattr(signal_insights.settings, "private_mode", False)
    captured: dict[str, object] = {}

    async def fake_enqueue(job_name, params, context):
        captured.update({"job_name": job_name, "params": params, "context": context})
        return {"status": "queued", "job_id": "job-1"}

    monkeypatch.setattr(signal_insights, "_enqueue_signal_insight_job", fake_enqueue)
    response = await signal_insights.backtest_signals(
        market="stock",
        source="all",
        days_forward=10,
        limit=2,
        context=TenantContext("tenant-1", "user-1", frozenset({"analyst"})),
    )

    assert response.success is True
    assert response.data == {"status": "queued", "job_id": "job-1"}
    assert captured["job_name"] == "SignalInsightsBacktestJob"

