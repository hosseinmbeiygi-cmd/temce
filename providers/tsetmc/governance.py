"""Shared safety controls for direct TSETMC/library transports.

These controls are intentionally separate from the BrsApi budget ledger:
direct TSETMC requests do not consume the BrsApi AIO allowance, but they still
need a local rate guard and a long cooldown after an upstream failure.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from apps.worker.rate_limiter import BucketSpec, ProviderRateLimiter

TSETMC_PUBLIC_PROVIDER_KEY = "tsetmc-public"
TSETMC_PUBLIC_SPEC = BucketSpec(capacity=5, refill_per_second=1.0)
TSETMC_FAILURE_COOLDOWN_SECONDS = 600.0


class TsetmcFailureCooldown:
    """Per-provider fail-closed cooldown after a transport error."""

    def __init__(
        self,
        *,
        duration_seconds: float = TSETMC_FAILURE_COOLDOWN_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._duration = max(0.0, float(duration_seconds))
        self._clock = clock or time.monotonic
        self._blocked_until: dict[str, float] = {}

    def blocked(self, key: str) -> bool:
        until = self._blocked_until.get(key, 0.0)
        if self._clock() >= until:
            self._blocked_until.pop(key, None)
            return False
        return True

    def mark_failure(self, key: str) -> None:
        self._blocked_until[key] = self._clock() + self._duration

    def clear(self, key: str) -> None:
        self._blocked_until.pop(key, None)


SHARED_TSETMC_LIMITER = ProviderRateLimiter()
SHARED_TSETMC_COOLDOWN = TsetmcFailureCooldown()

__all__ = [
    "SHARED_TSETMC_COOLDOWN",
    "SHARED_TSETMC_LIMITER",
    "TSETMC_FAILURE_COOLDOWN_SECONDS",
    "TSETMC_PUBLIC_PROVIDER_KEY",
    "TSETMC_PUBLIC_SPEC",
    "TsetmcFailureCooldown",
]
