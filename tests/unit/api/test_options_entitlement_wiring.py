from __future__ import annotations

from fastapi.routing import APIRoute

from apps.api.endpoints.options_frontend import router as frontend_router
from apps.api.endpoints.options_strategy import router as strategy_router


def _route(router, path: str, method: str) -> APIRoute:
    for route in router.routes:
        if isinstance(route, APIRoute) and route.path == path and method in route.methods:
            return route
    raise AssertionError(f"route not found: {method} {path}")


def _dependency_names(route: APIRoute) -> set[str]:
    return {getattr(dependency.call, "__name__", "") for dependency in route.dependant.dependencies}


def test_options_backtest_and_predict_are_metered_capabilities() -> None:
    expected = {"require_capability", "require_quota"}

    assert expected <= _dependency_names(_route(frontend_router, "/backtest", "POST"))
    assert expected <= _dependency_names(_route(frontend_router, "/predict", "POST"))


def test_actionable_product_signal_routes_are_metered() -> None:
    expected = {"require_capability", "require_quota"}

    assert expected <= _dependency_names(_route(strategy_router, "/strategy/product-signal", "POST"))
    assert expected <= _dependency_names(_route(strategy_router, "/strategy/product-signal/from-market", "POST"))
