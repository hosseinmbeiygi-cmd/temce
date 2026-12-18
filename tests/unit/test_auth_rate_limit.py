"""Regression tests for the auth endpoint brute-force rate limiting.

Covers the fixes in ``apps/api/endpoints/auth.py``:

- the original bug: bare keys (``auth:login``) checked against per-IP keys —
  ``RateLimiter.allow()`` returns True for unregistered keys, so brute-force
  protection silently never activated;
- AUTH-06: limits now flow through ``RateLimiter.allow_async`` (the Redis
  sliding window shared across workers), with the in-memory limiter as a
  deterministic fallback. These tests pin that fallback: buckets stay
  per-IP, per-endpoint and sliding-window based.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from apps.api.endpoints import auth as auth_module
from core.rate_limit.limiter import RateLimiter


@pytest.fixture
def limiter():
    """Fresh RateLimiter per test, wired into the auth module.

    ``core.cache.get_cache`` is forced to a client-less cache so
    ``allow_async`` deterministically takes its in-memory fallback instead of
    reaching for a real Redis (env-dependent).
    """
    lim = RateLimiter()
    with (
        patch.object(auth_module, "_limiter", lim),
        patch("core.cache.get_cache", return_value=SimpleNamespace(client=None)),
    ):
        yield lim


def _make_request(client_ip: str = "203.0.113.7"):
    """Build a minimal fake FastAPI Request with a client IP."""
    return SimpleNamespace(client=SimpleNamespace(host=client_ip))


class TestAuthRateLimit:
    """Verify login/register/change_password rate limiting actually blocks."""

    async def test_login_allows_burst_then_blocks(self, limiter: RateLimiter):
        """max_calls allowed attempts per IP, then one more raises 429."""
        max_calls, _window = auth_module._AUTH_LIMITS["login"]
        req = _make_request()
        for _ in range(max_calls):
            await auth_module._rate_limit_auth(req, "login")  # should not raise

        with pytest.raises(HTTPException) as exc_info:
            await auth_module._rate_limit_auth(req, "login")
        assert exc_info.value.status_code == 429
        assert "Retry-After" in exc_info.value.headers

    async def test_keys_are_ip_scoped(self, limiter: RateLimiter):
        """Different IPs get independent buckets — the original bug."""
        max_calls, _window = auth_module._AUTH_LIMITS["login"]
        ip_a = _make_request("203.0.113.1")
        ip_b = _make_request("203.0.113.2")

        for _ in range(max_calls):
            await auth_module._rate_limit_auth(ip_a, "login")
        with pytest.raises(HTTPException):
            await auth_module._rate_limit_auth(ip_a, "login")

        for _ in range(max_calls):
            await auth_module._rate_limit_auth(ip_b, "login")
        with pytest.raises(HTTPException):
            await auth_module._rate_limit_auth(ip_b, "login")

    async def test_endpoints_have_separate_buckets(self, limiter: RateLimiter):
        """login and register use distinct keys — exhausting one doesn't hit the other."""
        login_calls, _ = auth_module._AUTH_LIMITS["login"]
        register_calls, _ = auth_module._AUTH_LIMITS["register"]
        req = _make_request()

        for _ in range(login_calls):
            await auth_module._rate_limit_auth(req, "login")
        with pytest.raises(HTTPException):
            await auth_module._rate_limit_auth(req, "login")

        for _ in range(register_calls):
            await auth_module._rate_limit_auth(req, "register")
        with pytest.raises(HTTPException):
            await auth_module._rate_limit_auth(req, "register")

    async def test_window_resets_after_window_elapses(self, limiter: RateLimiter):
        """After the window elapses, the bucket refills (sliding window prunes)."""
        max_calls, window = auth_module._AUTH_LIMITS["login"]
        req = _make_request()

        for _ in range(max_calls):
            await auth_module._rate_limit_auth(req, "login")
        with pytest.raises(HTTPException):
            await auth_module._rate_limit_auth(req, "login")

        # Simulate time passing beyond the window (capture a real base FIRST —
        # patching time.monotonic would otherwise recurse into the mock).
        base = time.monotonic()
        with patch("core.rate_limit.limiter.time.monotonic", side_effect=lambda: base + window + 1.0):
            await auth_module._rate_limit_auth(req, "login")  # should not raise

    async def test_missing_client_ip_uses_unknown_key(self, limiter: RateLimiter):
        """Requests without a client fall back to a stable 'unknown' bucket."""
        max_calls, _window = auth_module._AUTH_LIMITS["login"]
        req = SimpleNamespace(client=None)

        for _ in range(max_calls):
            await auth_module._rate_limit_auth(req, "login")
        with pytest.raises(HTTPException):
            await auth_module._rate_limit_auth(req, "login")

    async def test_uses_the_distributed_window_when_redis_is_available(self):
        """allow_async (Redis path) is the primary enforcement, not the local one."""

        async def _fake_eval(*args, **kwargs):  # redis-py's eval is awaited
            return [1, 1]

        redis_cache = SimpleNamespace(client=SimpleNamespace(eval=_fake_eval))
        with (
            patch.object(auth_module, "_limiter", RateLimiter()),
            patch("core.cache.get_cache", return_value=redis_cache),
            patch("core.rate_limit.limiter.RateLimiter.allow") as local_allow,
        ):
            local_allow.return_value = True
            await auth_module._rate_limit_auth(_make_request(), "login")
        # The synchronous in-memory allow() must never be consulted directly.
        assert local_allow.call_count == 0


class TestAuthLimitsConfig:
    """Verify the declared per-endpoint limits match the config dict."""

    def test_config_has_all_endpoints(self):
        assert set(auth_module._AUTH_LIMITS) == {
            "login", "register", "change_password", "mfa_login", "mfa_setup",
            "mfa_confirm", "mfa_disable", "mfa_regenerate", "mfa_enroll",
            # FE-06: one ticket per (re)connect, capped per IP.
            "ws_ticket",
            # SEC-06: refresh/logout were unlimited.
            "refresh", "logout",
        }

    def test_config_entries_are_calls_per_window(self):
        for endpoint, (max_calls, window) in auth_module._AUTH_LIMITS.items():
            assert 1 <= max_calls <= 1000, f"{endpoint} max_calls out of range"
            assert 10 <= window <= 3600, f"{endpoint} window_seconds out of range"
