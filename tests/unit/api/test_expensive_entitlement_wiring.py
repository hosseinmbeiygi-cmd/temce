from __future__ import annotations

from fastapi.routing import APIRoute

from apps.api.endpoints.backtests import router as backtests_router
from apps.api.endpoints.ml import router as ml_router


def _route(router, path: str, method: str) -> APIRoute:
    for route in router.routes:
        if isinstance(route, APIRoute) and route.path == path and method in route.methods:
            return route
    raise AssertionError(f"route not found: {method} {path}")


def _dependency_names(route: APIRoute) -> set[str]:
    return {getattr(dependency.call, "__name__", "") for dependency in route.dependant.dependencies}


def test_expensive_backtest_actions_are_metered() -> None:
    expected = {"require_capability", "require_quota"}
    paths = {
        "/run",
        "/run-all",
        "/compare",
        "/generate",
        "/scan-indicators",
        "/walk-forward",
        "/monte-carlo",
        "/portfolio-run",
        "/cascade/run",
        "/adaptive/init",
        "/adaptive/coevolve",
    }

    for path in paths:
        assert expected <= _dependency_names(_route(backtests_router, path, "POST")), path


def test_ml_prediction_and_training_actions_are_metered() -> None:
    expected = {"require_capability", "require_quota"}
    prediction_paths = {"/predict/{model_id}", "/predict-real", "/predict-all"}
    training_paths = {"/train", "/train-all"}

    for path in prediction_paths | training_paths:
        assert expected <= _dependency_names(_route(ml_router, path, "POST")), path
