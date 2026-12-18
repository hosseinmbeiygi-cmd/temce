from __future__ import annotations

import pytest


class _FakeLimiter:
    def __init__(self, allowed: bool) -> None:
        self.allowed = allowed
        self.calls: list[dict[str, object]] = []

    async def acquire(self, key: str, **kwargs: object) -> bool:
        self.calls.append({"key": key, **kwargs})
        return self.allowed


class _FakeResponse:
    status_code = 200
    text = ""

    def json(self) -> list[dict[str, int]]:
        return [{"ok": 1}]


class _FakeAsyncClient:
    instances: list[_FakeAsyncClient] = []

    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs
        self.get_calls: list[tuple[str, dict[str, object]]] = []
        self.instances.append(self)

    async def __aenter__(self) -> _FakeAsyncClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def get(self, url: str, **kwargs: object) -> _FakeResponse:
        self.get_calls.append((url, kwargs))
        return _FakeResponse()


@pytest.mark.asyncio
async def test_tsetmc_client_uses_shared_limiter_and_disables_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    from services.tsetmc_client import TSETMC_PUBLIC_PROVIDER_KEY, TsetmcClient

    _FakeAsyncClient.instances.clear()
    monkeypatch.setattr("services.tsetmc_client.httpx.AsyncClient", _FakeAsyncClient)
    limiter = _FakeLimiter(allowed=True)

    result = await TsetmcClient(timeout=3, limiter=limiter)._get("/MarketData/MarketData")

    assert result.success is True
    assert limiter.calls[0]["key"] == TSETMC_PUBLIC_PROVIDER_KEY
    assert limiter.calls[0]["blocking"] is False
    assert _FakeAsyncClient.instances[0].kwargs["follow_redirects"] is False
    assert _FakeAsyncClient.instances[0].get_calls[0][0].endswith("/MarketData/MarketData")


@pytest.mark.asyncio
async def test_tsetmc_client_fails_closed_when_shared_limiter_denies() -> None:
    from services.tsetmc_client import TsetmcClient

    limiter = _FakeLimiter(allowed=False)
    result = await TsetmcClient(limiter=limiter)._get("/MarketData/MarketData")

    assert result.success is False
    assert "rate limit" in (result.error or "").lower()


@pytest.mark.asyncio
async def test_tsetmc_upstream_error_enters_cooldown_without_immediate_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from providers.tsetmc.governance import TsetmcFailureCooldown
    from services.tsetmc_client import TsetmcClient

    class _ErrorResponse:
        status_code = 503
        text = "temporarily unavailable"

        def json(self) -> list[dict[str, int]]:
            return []

    class _ErrorAsyncClient(_FakeAsyncClient):
        async def get(self, url: str, **kwargs: object) -> _ErrorResponse:
            self.get_calls.append((url, kwargs))
            return _ErrorResponse()

    now = [100.0]
    cooldown = TsetmcFailureCooldown(clock=lambda: now[0])
    limiter = _FakeLimiter(allowed=True)
    monkeypatch.setattr("services.tsetmc_client.httpx.AsyncClient", _ErrorAsyncClient)
    client = TsetmcClient(limiter=limiter, cooldown=cooldown)

    first = await client._get("/MarketData/MarketData")
    second = await client._get("/MarketData/MarketData")

    assert first.success is False
    assert second.success is False
    assert "10 minutes" in (second.error or "")
    assert _ErrorAsyncClient.instances[-1].get_calls.__len__() == 1


@pytest.mark.asyncio
async def test_generic_tsetmc_provider_transport_has_rate_guard_without_brsapi_ledger() -> None:
    from providers.base.http_client import HttpClient

    limiter = _FakeLimiter(allowed=False)
    client = HttpClient(
        base_url="https://cdn.tsetmc.com",
        provider_key="tsetmc-public",
        provider_rate_limiter=limiter,
    )

    result = await client.get("/api/MarketData/MarketData")

    assert result.success is False
    assert "rate limit" in (result.error or "").lower()
    assert limiter.calls[0]["key"] == "tsetmc-public"


def test_tsetmc_failure_cooldown_is_exactly_ten_minutes() -> None:
    from providers.tsetmc.governance import TsetmcFailureCooldown

    now = [100.0]
    cooldown = TsetmcFailureCooldown(clock=lambda: now[0])

    assert cooldown.blocked("tsetmc-public") is False
    cooldown.mark_failure("tsetmc-public")
    now[0] += 599.99
    assert cooldown.blocked("tsetmc-public") is True
    now[0] += 0.01
    assert cooldown.blocked("tsetmc-public") is False
