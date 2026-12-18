from __future__ import annotations

import pytest

from product_platform.entitlements.catalog import Capability
from product_platform.usage.redis_store import RedisUsageStore
from product_platform.usage.store import UsageLimit, UsageLimitExceeded


class FakeRedis:
    def __init__(self, result: list[int]) -> None:
        self.result = result
        self.calls: list[tuple[object, ...]] = []

    async def eval(self, *args: object) -> list[int]:
        self.calls.append(args)
        return self.result


@pytest.mark.asyncio
async def test_redis_store_uses_atomic_script_and_returns_remaining() -> None:
    redis = FakeRedis([3, 7, 0])
    store = RedisUsageStore(redis, key_prefix="test-usage")
    limit = UsageLimit("tenant-1", Capability.SIGNALS_BASIC, "2026-12", 10)

    result = await store.consume(limit, amount=3, operation_id="request-1")

    assert result.consumed == 3
    assert result.remaining == 7
    assert redis.calls[0][0] == RedisUsageStore.CONSUME_LUA
    assert redis.calls[0][1] == 2
    assert redis.calls[0][2].startswith("test-usage:")
    assert redis.calls[0][3].startswith("test-usage:op:")


@pytest.mark.asyncio
async def test_redis_store_raises_on_atomic_limit_rejection() -> None:
    redis = FakeRedis([-1, 0, 0])
    store = RedisUsageStore(redis)
    limit = UsageLimit("tenant-1", Capability.SIGNALS_BASIC, "2026-12", 10)

    with pytest.raises(UsageLimitExceeded):
        await store.consume(limit, amount=1, operation_id="request-2")


@pytest.mark.asyncio
async def test_redis_store_rejects_invalid_amount() -> None:
    store = RedisUsageStore(FakeRedis([0, 0, 0]))
    limit = UsageLimit("tenant-1", Capability.SIGNALS_BASIC, "2026-12", None)

    with pytest.raises(ValueError):
        await store.consume(limit, amount=0)
