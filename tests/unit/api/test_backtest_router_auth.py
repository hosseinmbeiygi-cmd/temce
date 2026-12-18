from __future__ import annotations


def test_backtest_router_requires_authenticated_user() -> None:
    from apps.api.dependencies import get_current_user
    from apps.api.endpoints.backtests import router

    assert any(dependency.dependency is get_current_user for dependency in router.dependencies)


def test_signal_insights_backtest_uses_central_capability_and_quota_gates() -> None:
    from apps.api.endpoints.signal_insights import router

    route = next(route for route in router.routes if route.path == "/backtest")
    dependency_names = {
        getattr(dependency.call, "__name__", "")
        for dependency in route.dependant.dependencies
    }

    assert "require_capability" in dependency_names
    assert "require_quota" in dependency_names
