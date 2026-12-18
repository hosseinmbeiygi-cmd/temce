"""Every operation must be authenticated or explicitly allowlisted.

The allowlist comes from scripts/auth_policy.py (one source of truth with the
CI gate); route expansion is implemented independently here on purpose, so a
bug in the gate cannot hide a route from the test.
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import settings  # noqa: E402
from scripts.auth_policy import (  # noqa: E402
    APP_LEVEL_PUBLIC_PATHS,
    AUTH_DEP_ATTR,
    AUTH_NAMES,
    MIN_OPERATIONS,
    PUBLIC_EXACT_PATHS,
    PUBLIC_PREFIXES,
    PUBLIC_READ_PREFIXES,
    WRITE_ONLY_AUTH_NAMES,
    WS_PUBLIC_ALLOWLIST,
)


def _iter_operations(routes, prefix="", inherited=frozenset()):
    for route in routes:
        context = getattr(route, "include_context", None)
        original = getattr(route, "original_router", None)
        if context is not None and original is not None:
            inherited_here = inherited
            for dep in getattr(context, "dependencies", None) or []:
                call = getattr(dep, "dependency", None) or getattr(dep, "call", None)
                if getattr(call, AUTH_DEP_ATTR, False):
                    inherited_here |= {AUTH_DEP_ATTR}
                name = getattr(call, "__name__", "") or ""
                if name:
                    inherited_here |= {name}
            yield from _iter_operations(
                original.routes,
                prefix + (getattr(context, "prefix", "") or ""),
                inherited_here,
            )
            continue
        path = getattr(route, "path", None)
        if path is not None:
            yield prefix + path, route, inherited


def _dependency_sets(dep, depth=0):
    names: set[str] = set()
    if dep is None or depth > 20:
        return names
    for sub in getattr(dep, "dependencies", None) or []:
        call = getattr(sub, "dependency", None) or getattr(sub, "call", None)
        if getattr(call, AUTH_DEP_ATTR, False):
            names.add(AUTH_DEP_ATTR)
        names.add(getattr(call, "__name__", "") or "")
        names |= _dependency_sets(sub, depth + 1)
    return names


def _operations(app):
    prefix = settings.api_prefix
    return [
        (path.removeprefix(prefix) or "/", route, inherited)
        for path, route, inherited in _iter_operations(app.routes)
    ]


def test_audit_sees_the_whole_surface(app) -> None:
    operations = _operations(app)
    assert len(operations) >= MIN_OPERATIONS, (
        f"only {len(operations)} operations found — FastAPI include_router() "
        "expansion is broken and the auth audit would be blind"
    )


def test_every_http_operation_is_guarded_or_allowlisted(app) -> None:
    violations: list[str] = []
    for path, route, inherited in _operations(app):
        methods = sorted(getattr(route, "methods", None) or [])
        if not methods:
            continue
        names = set(inherited) | _dependency_sets(getattr(route, "dependant", None))
        for method in methods:
            if path in APP_LEVEL_PUBLIC_PATHS or path in PUBLIC_EXACT_PATHS:
                continue
            if any(
                path == prefix or path.startswith(prefix + "/")
                for prefix in PUBLIC_PREFIXES
                if prefix
            ):
                continue
            if names & AUTH_NAMES or AUTH_DEP_ATTR in names:
                continue
            if any(
                path == prefix or path.startswith(prefix + "/")
                for prefix in PUBLIC_READ_PREFIXES
            ) and (names & WRITE_ONLY_AUTH_NAMES):
                continue
            violations.append(f"{method} {path}")
    assert not violations, "unauthenticated operations: " + ", ".join(sorted(violations))


def test_every_websocket_is_guarded_or_allowlisted(app) -> None:
    violations: list[str] = []
    for path, route, _inherited in _operations(app):
        if getattr(route, "methods", None):
            continue
        if path in WS_PUBLIC_ALLOWLIST:
            continue
        try:
            source = inspect.getsource(route.endpoint)
        except (OSError, TypeError):
            source = ""
        if "verify_websocket_token" not in source:
            violations.append(path)
    assert not violations, f"WebSockets without a handshake check: {violations}"


def test_gold_surface_is_actually_mounted(app) -> None:
    """A silent ImportError in Router.setup() must not hide 60+ operations."""
    paths = {path for path, _route, _inherited in _operations(app)}
    assert "/gold/health" in paths
    assert any(path.startswith("/gold/portfolio") for path in paths)


def test_precompute_websocket_refuses_a_tokenless_handshake(app) -> None:
    """P1-03: /ws/precompute used to accept any client that skipped the Origin check."""
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    with (
        TestClient(app) as client,
        pytest.raises(WebSocketDisconnect) as denied,
        client.websocket_connect("/api/v1/ws/precompute"),
    ):
        pass

    assert denied.value.code == 1008


def test_precompute_start_requires_admin_on_adapter_route(app, monkeypatch) -> None:
    """The adapter must preserve the canonical admin-only worker boundary."""
    from fastapi.testclient import TestClient

    from apps.api.endpoints import precompute as precompute_endpoint
    from core.security.tokens import create_access_token
    from schemas.common.responses import ApiResponse

    async def fake_start() -> ApiResponse[dict[str, object]]:
        return ApiResponse(success=True, data={"stub": True})

    monkeypatch.setattr(precompute_endpoint, "start_precompute_canonical", fake_start)
    token = create_access_token({"sub": "regular-user", "roles": ["user"], "type": "access"})

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/precompute/start",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 403, response.text


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/funds/v2/nav/tse:%D8%A2%DA%AF%D8%A7%D8%B3/latest",
        "/api/v1/funds/v2/ledger/tse:%D8%A2%DA%AF%D8%A7%D8%B3/trial-balance",
        "/api/v1/funds/v2/compliance/tse:%D8%A2%DA%AF%D8%A7%D8%B3/aml/alerts",
    ],
)
def test_fund_operator_surfaces_require_admin_on_app_mount(app, path) -> None:
    """Operational fund v2 surfaces must not expose global data to users."""
    from fastapi.testclient import TestClient

    from core.security.tokens import create_access_token

    token = create_access_token({"sub": "regular-user", "roles": ["user"], "type": "access"})
    with TestClient(app) as client:
        response = client.get(path, headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 403, response.text


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/funds/v2/monitoring"),
        ("POST", "/api/v1/funds/v2/discover"),
        ("GET", "/api/v1/funds/v2/quarantine"),
        ("POST", "/api/v1/funds/v2/quarantine/1/review"),
    ],
)
def test_fund_data_operations_require_admin_on_app_mount(app, method, path) -> None:
    """Fund discovery/quality operations must not be user-accessible."""
    from fastapi.testclient import TestClient

    from core.security.tokens import create_access_token

    token = create_access_token({"sub": "regular-user", "roles": ["user"], "type": "access"})
    with TestClient(app) as client:
        response = client.request(
            method,
            path,
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 403, response.text


def test_signal_insights_retrain_requires_admin_on_app_mount(app, monkeypatch) -> None:
    """Global model retraining must not be available to analyst-only tokens."""
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from core.security.tokens import create_access_token
    from services import auto_retrain_pipeline

    class _FakePipeline:
        async def retrain_all_markets(self, *, force: bool = False):
            return SimpleNamespace(success=True, value=[])

    monkeypatch.setattr(auto_retrain_pipeline, "AutoRetrainPipeline", _FakePipeline)
    token = create_access_token({"sub": "analyst-user", "roles": ["analyst"], "type": "access"})

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/signal-insights/retrain",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 403, response.text


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/ingestion/status"),
        ("POST", "/api/v1/ingestion/brsapi/sync"),
        ("POST", "/api/v1/ingestion/codal/sync"),
        ("GET", "/api/v1/ingestion/dead-letter/summary"),
    ],
)
def test_ingestion_operations_require_admin_on_app_mount(app, monkeypatch, method, path) -> None:
    """Ingestion and operational dead-letter controls must be admin-only."""
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from apps.api.endpoints import ingestion as ingestion_endpoint
    from core.security.tokens import create_access_token

    class _FakeIngestionService:
        async def status(self):
            return {}

        async def ingest_brsapi(self, symbols=None):
            return SimpleNamespace(success=True, symbols=symbols)

        async def ingest_codal(self, days=1):
            return SimpleNamespace(success=True, days=days)

    monkeypatch.setattr(ingestion_endpoint, "get_ingestion_service", lambda: _FakeIngestionService())
    monkeypatch.setattr("core.cache.get_cache", lambda: SimpleNamespace(client=None))
    token = create_access_token({"sub": "regular-user", "roles": ["user"], "type": "access"})

    with TestClient(app) as client:
        response = client.request(
            method,
            path,
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 403, response.text
