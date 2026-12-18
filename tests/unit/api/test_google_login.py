"""Google authorization, session creation, and MFA at the HTTP boundary."""

import asyncio
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.api.endpoints.auth import router
from core.config import settings
from core.database import get_session
from core.rate_limit import RateLimiter
from core.security import google_login
from models.product_platform import (
    PlanModel,
    SubscriptionItemModel,
    SubscriptionModel,
    TenantMembershipModel,
    TenantModel,
)
from models.user import UserModel, UserSessionModel


@pytest.fixture(autouse=True)
def isolate_rate_limits(monkeypatch):
    monkeypatch.setattr("apps.api.endpoints.auth._limiter", RateLimiter())


def test_unconfigured_google_returns_to_login(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "")
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/auth")
    with TestClient(app, follow_redirects=False) as client:
        response = client.get("/api/v1/auth/google/redirect")
    assert response.status_code == 303
    assert response.headers["location"] == "/auth/login?google=unavailable"


@pytest.fixture
def google_browser(tmp_path, monkeypatch):
    callback = "https://testserver/api/v1/auth/google/callback"
    for field, value in {
        "google_client_id": "test-client",
        "google_client_secret": SecretStr("private"),
        "google_redirect_uri": callback,
        "registration_open": True,
    }.items():
        monkeypatch.setattr(settings, field, value)
    pool = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'login.db'}")
    sessions = async_sessionmaker(pool, expire_on_commit=False)

    async def create_tables():
        async with pool.begin() as conn:
            for table in (
                UserModel.__table__,
                UserSessionModel.__table__,
                TenantModel.__table__,
                TenantMembershipModel.__table__,
                PlanModel.__table__,
                SubscriptionModel.__table__,
                SubscriptionItemModel.__table__,
            ):
                await conn.run_sync(table.create)

    asyncio.run(create_tables())

    async def session_override():
        async with sessions.begin() as session:
            yield session

    app = FastAPI()
    app.include_router(router, prefix="/api/v1/auth")
    app.dependency_overrides[get_session] = session_override
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(
        google_login._keys, "get_signing_key_from_jwt", lambda _: SimpleNamespace(key=private.public_key())
    )
    claims = {
        "iss": "https://accounts.google.com",
        "aud": "test-client",
        "sub": "stable-subject",
        "email_verified": True,
        "email": "owner@example.org",
        "iat": int(time.time()),
        "exp": int(time.time()) + 300,
    }

    def exchange(request):
        assert str(request.url) == "https://oauth2.googleapis.com/token"
        assert parse_qs(request.content.decode())["code_verifier"]
        return httpx.Response(200, json={"id_token": jwt.encode(claims, private, algorithm="RS256")})

    client_class = httpx.AsyncClient
    monkeypatch.setattr(
        google_login.httpx, "AsyncClient", lambda **kw: client_class(transport=httpx.MockTransport(exchange), **kw)
    )

    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:

        def begin():
            start = client.get("/api/v1/auth/google/redirect?redirect=/alerts")
            url = urlparse(start.headers["location"])
            assert url.hostname == "accounts.google.com"
            query = parse_qs(url.query)
            assert query["code_challenge_method"] == ["S256"]
            claims["nonce"] = query["nonce"][0]
            return query["state"][0]

        yield client, begin, callback, claims
    asyncio.run(pool.dispose())


def test_google_code_creates_reusable_local_session(google_browser):
    client, begin, callback, claims = google_browser
    state = begin()
    assert client.get(callback, params={"state": "wrong", "code": "abc"}).headers["location"].endswith("expired")
    state = begin()
    response = client.get(callback, params={"state": state, "code": "abc"})
    assert response.headers["location"] == "/alerts"
    assert settings.auth_cookie_name in client.cookies
    refresh = client.post("/api/v1/auth/refresh").json()
    assert refresh["data"]["user"]["email"] == "owner@example.org"
    assert refresh["data"]["user"]["roles"] == ["user"]
    first_id = refresh["data"]["user"]["id"]
    client.cookies.clear()
    state = begin()
    claims["email"] = "new@example.org"
    assert client.get(callback, params={"state": state, "code": "again"}).headers["location"] == "/alerts"
    assert client.post("/api/v1/auth/refresh").json()["data"]["user"]["id"] == first_id
    client.cookies.clear()
    state = begin()
    claims.update(sub="different-subject", email="owner@example.org")
    assert client.get(callback, params={"state": state, "code": "third"}).headers["location"].endswith("=link")
    assert settings.auth_cookie_name not in client.cookies
    state = begin()
    claims["nonce"] = "unexpected"
    assert client.get(callback, params={"state": state, "code": "bad"}).headers["location"].endswith("=failed")


def test_google_mfa_enrollment_and_one_time_recovery(google_browser, monkeypatch):
    from core.security.totp import generate_totp
    from tests.unit.test_mfa_recovery_and_enforcement import _FakeCache

    client, begin, callback, _ = google_browser
    cache = _FakeCache()
    monkeypatch.setattr("core.cache.get_cache", lambda: cache)
    monkeypatch.setattr(settings, "mfa_required_for_all", True)
    # Enrollment secrets must never appear in a JSON response (they are served
    # once via the provisioning QR image). Pin a deterministic test-only secret
    # so the TOTP code can be computed without weakening that contract.
    secret = "JBSWY3DPEHPK3PXP"
    monkeypatch.setattr("services.user_service.generate_totp_secret", lambda: secret)
    challenge = "/api/v1/auth/google/challenge"

    def enter_challenge():
        client.cookies.clear()
        response = client.get(callback, params={"state": begin(), "code": "google-code"})
        assert response.headers["location"] == "/auth/login?google=mfa"
        assert settings.auth_cookie_name not in client.cookies
        state = client.get(challenge).json()
        assert "secret" not in state  # never exposed in JSON
        return state

    enrollment = enter_challenge()
    assert enrollment["enrollment"] is True
    code = generate_totp(secret)
    response = client.post(challenge, json={"code": code})
    assert response.json()["next"] == "/alerts"
    assert response.headers["cache-control"] == "no-store"
    backup = response.json()["recovery_codes"][0]
    assert settings.auth_cookie_name in client.cookies

    assert enter_challenge()["enrollment"] is False  # MFA now enabled; challenge only
    response = client.post(challenge, json={"recovery_code": backup})
    assert response.json() == {"next": "/alerts"}
    assert settings.auth_cookie_name in client.cookies

    enter_challenge()
    response = client.post(challenge, json={"recovery_code": backup})
    assert response.json()["next"] == "/auth/login?google=invalid_code"
    assert settings.auth_cookie_name not in client.cookies


def test_google_link_requires_an_identified_account(google_browser, monkeypatch):
    monkeypatch.setenv("AUTH_DISABLED", "true")
    client, *_ = google_browser
    response = client.post("/api/v1/auth/google/link")
    assert response.status_code == 403
    assert google_login.COOKIE not in client.cookies
