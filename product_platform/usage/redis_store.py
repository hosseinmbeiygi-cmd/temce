from __future__ import annotations

import hashlib
from typing import Any

from product_platform.usage.store import UsageLimit, UsageLimitExceeded, UsageResult


class RedisUsageStore:
    """Atomic, multi-replica usage counter backed by Redis.

    The Lua script updates the counter and records an optional operation id in
    one Redis transaction. A retry with the same operation id therefore does
    not double-charge a tenant, even when two API replicas race.
    """

    CONSUME_LUA = """
local counter_key = KEYS[1]
local operation_key = KEYS[2]
local amount = tonumber(ARGV[1])
local maximum = tonumber(ARGV[2])
local ttl_seconds = tonumber(ARGV[3])
local operation_id = ARGV[4]

if operation_id ~= '' then
    local previous = redis.call('GET', operation_key)
    if previous then
        local consumed = tonumber(previous)
        local remaining = maximum < 0 and -1 or math.max(0, maximum - consumed)
        return {consumed, remaining, 1}
    end
end

local current = tonumber(redis.call('GET', counter_key) or '0')
local next_value = current + amount
if maximum >= 0 and next_value > maximum then
    return {-1, math.max(0, maximum - current), 0}
end

redis.call('SET', counter_key, next_value, 'EX', ttl_seconds)
if operation_id ~= '' then
    redis.call('SET', operation_key, next_value, 'EX', ttl_seconds)
end
local remaining = maximum < 0 and -1 or math.max(0, maximum - next_value)
return {next_value, remaining, 0}
"""

    def __init__(self, redis: Any, *, key_prefix: str = "temce:usage", ttl_seconds: int = 2_678_400) -> None:
        if not key_prefix.strip():
            raise ValueError("key_prefix must not be empty")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._redis = redis
        self._key_prefix = key_prefix.strip(":")
        self._ttl_seconds = ttl_seconds

    async def consume(
        self,
        limit: UsageLimit,
        *,
        amount: int = 1,
        operation_id: str | None = None,
    ) -> UsageResult:
        if amount <= 0:
            raise ValueError("amount must be positive")
        maximum = -1 if limit.maximum is None else limit.maximum
        digest = hashlib.sha256(
            f"{limit.tenant_id}:{limit.capability.value}:{limit.period}".encode()
        ).hexdigest()
        counter_key = f"{self._key_prefix}:{digest}"
        operation_digest = hashlib.sha256((operation_id or "").encode()).hexdigest()
        operation_key = f"{self._key_prefix}:op:{digest}:{operation_digest}"
        result = await self._redis.eval(
            self.CONSUME_LUA,
            2,
            counter_key,
            operation_key,
            amount,
            maximum,
            self._ttl_seconds,
            operation_id or "",
        )
        consumed = int(result[0])
        if consumed < 0:
            raise UsageLimitExceeded(
                f"usage limit exceeded for {limit.tenant_id}:{limit.capability.value}"
            )
        remaining_raw = int(result[1])
        return UsageResult(consumed, None if maximum < 0 else remaining_raw)
