from __future__ import annotations

from dataclasses import dataclass
from threading import RLock

from product_platform.entitlements.catalog import Capability


@dataclass(frozen=True, slots=True)
class UsageLimit:
    tenant_id: str
    capability: Capability
    period: str
    maximum: int | None


@dataclass(frozen=True, slots=True)
class UsageResult:
    consumed: int
    remaining: int | None


class UsageLimitExceeded(RuntimeError):
    """Raised before a usage operation can exceed its tenant limit."""


class InMemoryUsageStore:
    """Reference adapter for tests and local development.

    Production should provide the same contract with an atomic Redis/SQL
    implementation. ``operation_id`` makes retries idempotent.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._consumed: dict[tuple[str, Capability, str], int] = {}
        self._operations: dict[tuple[str, Capability, str, str], int] = {}

    def limit(
        self,
        tenant_id: str,
        capability: Capability,
        *,
        period: str,
        maximum: int | None,
    ) -> UsageLimit:
        if not tenant_id.strip():
            raise ValueError("tenant_id must not be empty")
        if not period.strip():
            raise ValueError("period must not be empty")
        if maximum is not None and maximum < 0:
            raise ValueError("maximum must be non-negative or None")
        return UsageLimit(tenant_id, capability, period, maximum)

    def consume(self, limit: UsageLimit, *, amount: int = 1, operation_id: str | None = None) -> UsageResult:
        if amount <= 0:
            raise ValueError("amount must be positive")

        key = (limit.tenant_id, limit.capability, limit.period)
        operation_key = (*key, operation_id) if operation_id is not None else None
        with self._lock:
            if operation_key is not None and operation_key in self._operations:
                consumed = self._operations[operation_key]
                return UsageResult(consumed, self._remaining(consumed, limit.maximum))

            consumed = self._consumed.get(key, 0)
            next_consumed = consumed + amount
            if limit.maximum is not None and next_consumed > limit.maximum:
                raise UsageLimitExceeded(
                    f"usage limit exceeded for {limit.tenant_id}:{limit.capability.value}"
                )

            self._consumed[key] = next_consumed
            if operation_key is not None:
                self._operations[operation_key] = next_consumed
            return UsageResult(next_consumed, self._remaining(next_consumed, limit.maximum))

    @staticmethod
    def _remaining(consumed: int, maximum: int | None) -> int | None:
        return None if maximum is None else maximum - consumed
