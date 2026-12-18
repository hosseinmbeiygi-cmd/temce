from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_cancellation_store_uses_scoped_key(monkeypatch) -> None:
    from jobs.cancellation import is_cancel_requested, request_cancel

    class FakeRedis:
        def __init__(self):
            self.values = {}

        async def set(self, key, value, ex=None):
            self.values[key] = value
            return True

        async def get(self, key):
            return self.values.get(key)

    redis = FakeRedis()
    monkeypatch.setattr("jobs.cancellation._redis_client", lambda: redis)

    assert await request_cancel("job-123") is True
    assert await is_cancel_requested("job-123") is True
    assert await is_cancel_requested("job-other") is False


@pytest.mark.asyncio
async def test_cancellation_request_fails_closed_without_redis(monkeypatch) -> None:
    from jobs.cancellation import request_cancel

    monkeypatch.setattr("jobs.cancellation._redis_client", lambda: None)

    assert await request_cancel("job-123") is False

