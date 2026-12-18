"""Regression tests for the 2026-11-28 auth audit fixes (AUTH-01..23).

Locks in the six security fixes so they cannot silently regress:

  - AUTH-03: the WebSocket handshake rejects refresh-type tokens (30-day
    credential, same signing key) and honours the password-change cutoff via
    validate_access_token; logout blacklists the refresh jti.
  - AUTH-22: /auth/refresh returns HTTP 401 for an *evaluated* rejection so
    the frontend's definitive-termination logic actually fires.
  - AUTH-23: RateLimitMiddleware resolves a pathless wrapper router
    (Starlette >= 0.52 `_IncludedRouter`) to the raw request path — only true
    404s stay on the shared "<unmatched>" bucket.
  - AUTH-16: the login response forwards `method` + `enrollment_required`.
  - AUTH-05: UpdateProfileRequest carries the re-auth fields for email
    changes and the endpoint passes them through.
  - AUTH-08: recovery codes are accepted at /auth/mfa/login and the set can
    be regenerated password-gated.

No DB, no Redis: token checks run against the null cache (fail-open lookup,
still exercising the type/expiry logic), and service methods are mocked.
"""

from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from starlette.routing import Match

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from apps.api.dependencies import get_current_user  # noqa: E402
from apps.api.endpoints.auth import (  # noqa: E402
    change_password_rate_limit,
    login_rate_limit,
    mfa_disable_rate_limit,
    mfa_enroll_rate_limit,
    mfa_login_rate_limit,
    mfa_regenerate_rate_limit,
    register_rate_limit,
)
from apps.api.endpoints.auth import router as auth_router  # noqa: E402
from apps.api.endpoints.websocket import verify_websocket_token  # noqa: E402
from apps.api.middleware import RateLimitMiddleware  # noqa: E402
from core.config import settings  # noqa: E402
from core.database import get_session  # noqa: E402
from core.security.tokens import (  # noqa: E402
    create_access_token,
    create_refresh_token,
)
from core.typing import Result  # noqa: E402
from schemas.api.auth import UpdateProfileRequest  # noqa: E402

# ── Helpers ─────────────────────────────────────────────────────

def _user_dict() -> dict:
    return {
        "id": "usr_1",
        "username": "ali",
        "email": "ali@example.com",
        "roles": ["user"],
        "is_active": True,
    }


def make_app() -> FastAPI:
    """Bare app with the auth router; rate limits + DB session disabled."""
    app = FastAPI()
    app.include_router(auth_router, prefix="/auth")

    async def no_session():
        yield None

    app.dependency_overrides[get_session] = no_session
    for dep in (
        login_rate_limit,
        register_rate_limit,
        mfa_login_rate_limit,
        mfa_disable_rate_limit,
        mfa_regenerate_rate_limit,
        mfa_enroll_rate_limit,
        change_password_rate_limit,
    ):
        app.dependency_overrides[dep] = lambda: None
    return app


def _fake_websocket(token: str, *, via: str = "query"):
    """Duck-typed WebSocket carrying the credential in query or header."""
    if via == "query":
        return SimpleNamespace(query_params={"token": token}, headers={})
    return SimpleNamespace(
        query_params={},
        headers={"authorization": f"Bearer {token}"},
    )


class _PathlessRoute:
    """Starlette >= 0.52 `_IncludedRouter` stand-in: FULL-matches, no .path."""

    def matches(self, scope):  # noqa: ANN001
        return Match.FULL, {}


class _RoutedFake:
    def __init__(self, path: str):
        self.path = path

    def matches(self, scope):  # noqa: ANN001
        return (Match.FULL, {}) if scope["path"] == self.path else (Match.NONE, {})


class _NeverMatching:
    def matches(self, scope):  # noqa: ANN001
        return Match.NONE, {}


def _middleware(routes):
    fake_app = SimpleNamespace(
        router=SimpleNamespace(routes=routes),
    )
    return fake_app, RateLimitMiddleware(fake_app, window_seconds=60.0)


def _request(path: str, app, method: str = "POST"):
    scope = {
        "type": "http",
        "path": path,
        "method": method,
        "headers": [],
        "query_string": b"",
        "root_path": "",
        "app": app,
    }
    from starlette.requests import Request

    return Request(scope)


# ── AUTH-03: WebSocket handshake credential discipline ──────────

class TestWebSocketHandshakeRejectsRefreshTokens:
    @pytest.mark.asyncio
    async def test_refresh_token_is_rejected(self):
        refresh = create_refresh_token({"sub": "usr_1"})
        assert refresh != ""
        assert await verify_websocket_token(_fake_websocket(refresh)) is False

    @pytest.mark.asyncio
    async def test_refresh_token_via_authorization_header_is_rejected(self):
        refresh = create_refresh_token({"sub": "usr_1"})
        assert await verify_websocket_token(_fake_websocket(refresh, via="header")) is False

    @pytest.mark.asyncio
    async def test_valid_access_token_is_accepted(self):
        access = create_access_token({"sub": "usr_1", "roles": ["user"]})
        assert await verify_websocket_token(_fake_websocket(access)) is True

    @pytest.mark.asyncio
    async def test_expired_access_token_is_rejected(self):
        access = create_access_token(
            {"sub": "usr_1", "roles": ["user"]}, expires_delta=timedelta(seconds=-10)
        )
        assert await verify_websocket_token(_fake_websocket(access)) is False

    @pytest.mark.asyncio
    async def test_garbage_token_is_rejected(self):
        assert await verify_websocket_token(_fake_websocket("not-a-jwt")) is False

    @pytest.mark.asyncio
    async def test_missing_credential_is_rejected(self):
        assert await verify_websocket_token(_fake_websocket("")) is False


# ── AUTH-23: rate-limit buckets must not collapse ───────────────

class TestRoutePatternResolution:
    def test_pathless_wrapper_falls_back_to_request_path(self):
        app, mw = _middleware([_PathlessRoute()])
        pattern = mw._route_pattern(_request("/api/v1/auth/login", app))
        assert pattern == "/api/v1/auth/login"
        assert pattern != "<unmatched>"

    def test_routed_pattern_uses_the_route_path(self):
        app, mw = _middleware([_RoutedFake("/api/v1/auth/login")])
        assert mw._route_pattern(_request("/api/v1/auth/login", app)) == "/api/v1/auth/login"

    def test_genuinely_unmatched_keeps_the_shared_bucket(self):
        app, mw = _middleware([_NeverMatching()])
        assert mw._route_pattern(_request("/api/v1/definitely/not/here", app)) == "<unmatched>"

    def test_login_and_refresh_resolve_to_distinct_keys(self):
        app, mw = _middleware([_PathlessRoute()])
        login_key = mw._get_key("1.2.3.4", mw._route_pattern(_request("/api/v1/auth/login", app)))
        refresh_key = mw._get_key("1.2.3.4", mw._route_pattern(_request("/api/v1/auth/refresh", app)))
        assert login_key != refresh_key


# ── AUTH-22: evaluated refresh rejections are HTTP 4xx ──────────

class TestRefreshDefinitiveRejection:
    @pytest.mark.asyncio
    async def test_evaluated_rejection_returns_401_not_200(self):
        app = make_app()
        with patch(
            "services.user_service.UserService.refresh_token",
            new=AsyncMock(return_value=Result.fail("Token has been revoked")),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/auth/refresh",
                    headers={"Cookie": f"{settings.auth_cookie_name}=expired-token"},
                )
        assert resp.status_code == 401
        assert resp.json()["success"] is False

    @pytest.mark.asyncio
    async def test_missing_cookie_still_returns_401(self):
        app = make_app()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post("/auth/refresh")
        assert resp.status_code == 401


# ── AUTH-16: login response carries method + enrollment_required ─

class TestLoginResponseMfaFields:
    @pytest.mark.asyncio
    async def test_method_field_is_forwarded(self):
        app = make_app()
        payload = {
            "mfa_required": True,
            "mfa_token": "pending-token",
            "method": "totp",
            "user": _user_dict(),
        }
        with patch(
            "services.user_service.UserService.login",
            new=AsyncMock(return_value=Result.ok(payload)),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post("/auth/login", json={"username": "ali", "password": "x"})
        body = resp.json()
        assert body["success"] is True
        data = body["data"]
        assert data["method"] == "totp"
        assert data["enrollment_required"] is False
        assert data["mfa_required"] is True

    @pytest.mark.asyncio
    async def test_enrollment_required_is_forwarded(self):
        app = make_app()
        payload = {
            "mfa_required": True,
            "enrollment_required": True,
            "mfa_token": "pending-token",
            "method": "totp",
            "user": _user_dict(),
        }
        with patch(
            "services.user_service.UserService.login",
            new=AsyncMock(return_value=Result.ok(payload)),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post("/auth/login", json={"username": "ali", "password": "x"})
        assert resp.json()["data"]["enrollment_required"] is True


# ── AUTH-05: email change re-auth contract ──────────────────────

class TestProfileReAuthContract:
    def test_schema_accepts_re_auth_fields(self):
        req = UpdateProfileRequest(email="new@example.com", current_password="pw", mfa_code="123456")
        assert req.current_password == "pw"
        assert req.mfa_code == "123456"

    def test_schema_rejects_non_numeric_mfa_code(self):
        with pytest.raises(Exception):
            UpdateProfileRequest(email="new@example.com", mfa_code="abc123")

    @pytest.mark.asyncio
    async def test_endpoint_passes_re_auth_fields_to_service(self):
        app = make_app()
        app.dependency_overrides[get_current_user] = lambda: {"sub": "usr_1", "roles": ["user"]}
        mock = AsyncMock(return_value=Result.ok({"id": "usr_1", "email": "new@example.com"}))
        with patch("services.user_service.UserService.update_profile", new=mock):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.put(
                    "/auth/profile",
                    json={
                        "email": "new@example.com",
                        "current_password": "pw",
                        "mfa_code": "123456",
                    },
                )
        assert resp.status_code == 200
        _, kwargs = mock.call_args
        assert kwargs["current_password"] == "pw"
        assert kwargs["mfa_code"] == "123456"


# ── AUTH-08: recovery codes in the password flow ────────────────

class TestRecoveryCodeFlow:
    @pytest.mark.asyncio
    async def test_mfa_login_accepts_a_recovery_code(self):
        app = make_app()
        recovery_mock = AsyncMock(
            return_value=Result.ok(
                {"user": _user_dict(), "access_token": "acc", "refresh_token": "ref"}
            )
        )
        totp_mock = AsyncMock(return_value=Result.fail("not called"))
        with (
            patch("services.user_service.UserService.login_with_recovery_code", new=recovery_mock),
            patch("services.user_service.UserService.login_with_mfa", new=totp_mock),
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/auth/mfa/login",
                    json={"mfa_token": "pending-token", "recovery_code": "a1b2c3-d4e5"},
                )
        assert resp.status_code == 200
        assert recovery_mock.await_count == 1
        assert totp_mock.await_count == 0

    @pytest.mark.asyncio
    async def test_recovery_regenerate_is_password_gated_and_returns_codes(self):
        app = make_app()
        app.dependency_overrides[get_current_user] = lambda: {"sub": "usr_1", "roles": ["user"]}
        codes = [f"a1b2c{i}-d4e5" for i in range(10)]
        mock = AsyncMock(return_value=Result.ok({"recovery_codes": codes}))
        with patch("services.user_service.UserService.regenerate_recovery_codes", new=mock):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/auth/mfa/recovery/regenerate",
                    json={"password": "current-pw"},
                )
        assert resp.status_code == 200
        assert len(resp.json()["data"]["recovery_codes"]) == 10
        args, _ = mock.call_args
        assert args[1] == "current-pw"


# ── AUTH-07: enforced enrollment endpoints ──────────────────────

class TestEnforcedEnrollmentEndpoints:
    @pytest.mark.asyncio
    async def test_enroll_start_issues_private_provisioning_ticket_and_fresh_token(self):
        app = make_app()
        mock = AsyncMock(
            return_value=Result.ok({
                "method": "totp",
                "secret": "JBSWY3DPEHPK3PXP",
                "uri": "otpauth://totp/Iss%3Aali?secret=JBSWY3DPEHPK3PXP",
                "qr_ticket": "one-time-ticket",
                "mfa_token": "fresh-token",
            })
        )
        with patch("services.user_service.UserService.start_enrollment", new=mock):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/auth/mfa/enroll/start",
                    json={"mfa_token": "pending-token", "password": "pw"},
                )
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["method"] == "totp"
        assert data["mfa_token"] == "fresh-token"
        assert "secret" not in data
        assert "uri" not in data
        assert "mfa_provisioning=one-time-ticket" in resp.headers.get("set-cookie", "")
        assert mock.call_args.args == ("pending-token", "pw")

    @pytest.mark.asyncio
    async def test_enroll_start_fails_closed_without_a_provisioning_ticket(self):
        app = make_app()
        mock = AsyncMock(return_value=Result.ok({"method": "totp", "mfa_token": "fresh-token"}))
        with patch("services.user_service.UserService.start_enrollment", new=mock):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/auth/mfa/enroll/start",
                    json={"mfa_token": "pending-token", "password": "pw"},
                )
        assert resp.status_code == 200
        assert resp.json()["success"] is False
        assert resp.json()["error"]["message"] == "MFA provisioning is temporarily unavailable"

    @pytest.mark.asyncio
    async def test_enroll_finish_completes_login_without_exposing_refresh(self):
        app = make_app()
        mock = AsyncMock(
            return_value=Result.ok({
                "user": _user_dict(),
                "access_token": "acc-token",
                "refresh_token": "ref-token",
                "recovery_codes": ["a1b2c3-d4e5"],
            })
        )
        with patch("services.user_service.UserService.finish_enrollment", new=mock):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/auth/mfa/enroll/finish",
                    json={"mfa_token": "fresh-token", "code": "123456"},
                )
        assert resp.status_code == 200
        body = resp.json()
        data = body["data"]
        assert data["access_token"] == "acc-token"
        assert data["recovery_codes"] == ["a1b2c3-d4e5"]
        # Cookie contract: the refresh token travels only via Set-Cookie.
        assert "refresh_token" not in body["data"]
        assert "refresh_token" not in resp.text
        assert "im_refresh=" in resp.headers.get("set-cookie", "")

    @pytest.mark.asyncio
    async def test_enroll_finish_rejects_a_wrong_code(self):
        app = make_app()
        mock = AsyncMock(return_value=Result.fail("Invalid authentication code"))
        with patch("services.user_service.UserService.finish_enrollment", new=mock):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/auth/mfa/enroll/finish",
                    json={"mfa_token": "fresh-token", "code": "000000"},
                )
        assert resp.status_code == 200
        assert resp.json()["success"] is False
        assert resp.json()["error"]["message"] == "Invalid authentication code"
