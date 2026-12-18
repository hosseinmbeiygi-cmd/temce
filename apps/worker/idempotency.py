"""Idempotency store for background task handlers.

Every background sync job needs to be safe to re-run: a transient network
blip during the third call into BrsApi.ir should let the worker re-execute
the whole job without re-inserting the same 800-symbol quote snapshot. The
classical answer is an *idempotency key* persisted with the work — when the
worker sees the same key twice, it short-circuits and returns the original
result.

This module owns that persistence layer. Handlers compute a stable
``idempotency_key`` from the inputs (``(job_name, sync_window, params_hash)``
for the periodic market sync pipeline), and:

* ``begin(key, ttl=…)`` reserves the slot — returns ``True`` when this
  caller is the one that should run, ``False`` otherwise;
* ``record(key, outcome)`` records the final result so a future caller
  with the same key can replay it without executing the work again;
* ``release(key)`` unlocks the slot for replays (e.g. a failed run that
  we want to retry manually with operator intervention).

Redis is the canonical store (atomic ``SET NX EX`` so two workers cannot
both claim the same key). When Redis is unavailable the store falls back to
a single-process dict that mirrors the same contract, so tests and dev
runs don't need a running Redis.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from core.cache import get_cache
from core.logging import get_logger

logger = get_logger(__name__)


# ── Outcome model ────────────────────────────────────────────


class IdempotencyState(StrEnum):
    """Lifecycle states recorded against an idempotency key.

    The state lives next to the outcome so a retry of a key that previously
    failed can be distinguished from a brand-new run, and a replay never
    mistook a side-effect-free "skipped" for a successful sync.
    """

    IN_PROGRESS = "in_progress"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class IdempotencyOutcome:
    """What happened on the first (and only) legitimate run of *key*.

    ``last_error_type`` is an executor-only convenience — it carries the
    failure category (``TimeoutError``, ``ConnectionError``, …) so the
    retry loop can decide whether to backoff or fast-fail. It is *not*
    persisted: when the outcome round-trips through Redis the type is
    lost, the executor reconstructs it from the error string on lookup.
    """

    state: IdempotencyState
    data: dict[str, Any]
    error: str = ""
    recorded_at: float = 0.0
    last_error_type: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "data": dict(self.data),
            "error": self.error,
            "recorded_at": self.recorded_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> IdempotencyOutcome:
        error = str(raw.get("error") or "")
        return cls(
            state=IdempotencyState(raw.get("state", "failed")),
            data=dict(raw.get("data") or {}),
            error=error,
            recorded_at=float(raw.get("recorded_at") or 0.0),
            last_error_type=_extract_error_type(error),
        )


# ── Store ────────────────────────────────────────────────────


class IdempotencyStore:
    """Reserve/record/release idempotency keys (Redis-backed with in-mem fallback).

    Design intent:

    * **Atomic claim.** ``begin`` is the only point at which two workers
      could disagree about who runs the work, and it must be a single
      round-trip so the loser drops out cleanly;
    * **Outcome replay.** ``lookup(key)`` is the path a retry uses to
      short-circuit without re-running side-effects;
    * **Bounded memory.** ``begin`` always sets a TTL so a crashed worker
      leaves the key reclaimable once the TTL expires;
    * **Graceful degradation.** Without Redis the in-memory dict keeps
      the contract identical — useful for unit tests and dev runs.
    """

    REDIS_PREFIX = "idem:job:"
    DEFAULT_TTL_SECONDS = 86_400  # 24h: large enough to span a daily sync cycle

    def __init__(
        self,
        client: Any | None = None,
        default_ttl: float = DEFAULT_TTL_SECONDS,
    ) -> None:
        self._client = client
        self._default_ttl = float(default_ttl)
        # key → (state, payload_dict, expires_monotonic) ; falls back when no Redis.
        self._memory: dict[str, tuple[IdempotencyState, dict[str, Any], float]] = {}
        self._lock = asyncio.Lock()

    # ── Redis plumbing ──────────────────────────────────

    def _redis(self) -> Any | None:
        if self._client is not None:
            return self._client
        try:
            return get_cache().client
        except Exception:  # noqa: BLE001
            return None

    def _key(self, idempotency_key: str) -> str:
        return f"{self.REDIS_PREFIX}{idempotency_key}"

    # ── Public API ──────────────────────────────────────

    async def begin(
        self,
        idempotency_key: str,
        *,
        ttl: float | None = None,
        payload: dict[str, Any] | None = None,
    ) -> bool:
        """Reserve *idempotency_key* for this caller.

        Returns ``True`` when this caller successfully claimed the slot
        and is responsible for running the work; ``False`` when a previous
        run already owns it (the caller should replay it via ``lookup``).
        """
        ttl = float(ttl if ttl is not None else self._default_ttl)
        if ttl <= 0:
            raise ValueError("Idempotency TTL must be positive")

        # Redis treats ``EX 0`` as 'no expiry' — clamp to a minimum of 1s so a
        # sub-second TTL doesn't accidentally pin the key forever.
        redis_ttl = max(1, int(ttl))

        client = self._redis()
        if client is not None:
            try:
                envelope = {
                    "state": IdempotencyState.IN_PROGRESS.value,
                    "data": payload or {},
                    "error": "",
                    "recorded_at": time.time(),
                }
                # SET ... NX EX is atomic: two workers cannot both claim.
                won = await client.set(
                    self._key(idempotency_key),
                    json.dumps(envelope, ensure_ascii=False, default=str),
                    nx=True,
                    ex=redis_ttl,
                )
                if won:
                    logger.info(
                        "Idempotency reserved %s (ttl=%ds)",
                        idempotency_key,
                        redis_ttl,
                    )
                return bool(won)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Idempotency redis begin failed for %s; using in-memory fallback: %s",
                    idempotency_key,
                    exc,
                )
        return await self._begin_memory(idempotency_key, ttl, payload or {})

    async def record(
        self,
        idempotency_key: str,
        state: IdempotencyState,
        data: dict[str, Any] | None = None,
        error: str = "",
    ) -> IdempotencyOutcome:
        """Persist the final outcome against *idempotency_key*.

        Always refreshes the TTL so a successful replay stays recordable
        for the same window the next caller would.
        """
        if ttl_error := _validate_state(state):
            raise ValueError(ttl_error)
        outcome = IdempotencyOutcome(
            state=state,
            data=data or {},
            error=error,
            recorded_at=time.time(),
        )

        client = self._redis()
        if client is not None:
            try:
                await client.set(
                    self._key(idempotency_key),
                    json.dumps(outcome.to_dict(), ensure_ascii=False, default=str),
                    ex=int(self._default_ttl),
                )
                return outcome
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Idempotency redis record failed for %s; using in-memory fallback: %s",
                    idempotency_key,
                    exc,
                )
        await self._set_memory(
            idempotency_key, IdempotencyState.IN_PROGRESS, outcome.to_dict()
        )
        await self._set_memory(idempotency_key, state, outcome.to_dict())
        return outcome

    async def lookup(self, idempotency_key: str) -> IdempotencyOutcome | None:
        """Return the recorded outcome for *idempotency_key*, or ``None``.

        A still-running reservation (``IN_PROGRESS``) is treated as
        "not yet present" — otherwise a crashed worker would silence
        retries forever. The same contract applies to the in-memory
        backend.
        """
        client = self._redis()
        if client is not None:
            try:
                raw = await client.get(self._key(idempotency_key))
                if raw is None:
                    return None
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8")
                outcome = IdempotencyOutcome.from_dict(json.loads(raw))
                if outcome.state == IdempotencyState.IN_PROGRESS:
                    return None
                return outcome
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Idempotency redis lookup failed for %s: %s", idempotency_key, exc
                )
        return self._lookup_memory(idempotency_key)

    async def release(self, idempotency_key: str) -> bool:
        """Drop a key so a fresh run may begin (operator retries, manual rerun).

        Returns ``True`` when a record actually existed and was removed.
        """
        client = self._redis()
        if client is not None:
            try:
                removed = await client.delete(self._key(idempotency_key))
                return bool(removed)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Idempotency redis release failed for %s: %s",
                    idempotency_key,
                    exc,
                )
        async with self._lock:
            return self._memory.pop(idempotency_key, None) is not None

    async def clear(self) -> None:
        """Reset the in-memory fallback (tests only). Redis records expire via TTL."""
        async with self._lock:
            self._memory.clear()

    # ── In-memory helpers ───────────────────────────────

    async def _begin_memory(
        self,
        key: str,
        ttl: float,
        payload: dict[str, Any],
    ) -> bool:
        async with self._lock:
            self._purge(now=time.monotonic())
            existing = self._memory.get(key)
            if existing is not None:
                return False
            self._memory[key] = (
                IdempotencyState.IN_PROGRESS,
                payload,
                time.monotonic() + ttl,
            )
            return True

    async def _set_memory(
        self,
        key: str,
        state: IdempotencyState,
        payload: dict[str, Any],
    ) -> None:
        async with self._lock:
            self._memory[key] = (state, payload, time.monotonic() + self._default_ttl)

    def _lookup_memory(self, key: str) -> IdempotencyOutcome | None:
        existing = self._memory.get(key)
        if existing is None:
            return None
        state, payload, expires = existing
        if time.monotonic() >= expires:
            self._memory.pop(key, None)
            return None
        if state == IdempotencyState.IN_PROGRESS:
            # An unfinished reservation is not replayable — treat as not present
            # so a stuck key (worker crashed before ``record``) can be retried.
            return None
        return IdempotencyOutcome.from_dict(
            {"state": state.value, **payload, "error": payload.get("error", "")}
        )

    def _purge(self, *, now: float) -> None:
        for key in [k for k, (_, _, expires) in self._memory.items() if expires <= now]:
            self._memory.pop(key, None)


# ── Helpers ──────────────────────────────────────────────────


def make_idempotency_key(
    *,
    job_name: str,
    params: dict[str, Any] | None = None,
    window: str | None = None,
    extra: Iterable[Any] = (),
) -> str:
    """Stable hash for a job invocation.

    The key format ``job:<name>:<window>:<sha256>`` keeps the surface
    readable in Redis (``KEYS rl:idem:job:SyncQuotesJob:*`` to find a class
    of jobs) while still encoding every parameter that matters for
    correctness. ``window`` is typically a date or cron tick so a daily
    sync's key never collides with the next day's run.
    """
    body = {
        "job": job_name,
        "window": window or "",
        "params": _sort_dict(params or {}),
        "extra": list(extra),
    }
    digest = hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:16]
    return f"job:{job_name}:{window or 'adhoc'}:{digest}"


def _sort_dict(value: dict[str, Any]) -> dict[str, Any]:
    """Sort dict keys at every level so the digest is stable across runs."""
    out: dict[str, Any] = {}
    for key in sorted(value):
        nested = value[key]
        if isinstance(nested, dict):
            out[key] = _sort_dict(nested)
        elif isinstance(nested, list):
            out[key] = [_sort_dict(item) if isinstance(item, dict) else item for item in nested]
        else:
            out[key] = nested
    return out


def _validate_state(state: IdempotencyState) -> str | None:
    if state == IdempotencyState.IN_PROGRESS:
        return "IdempotencyState.IN_PROGRESS is not a terminal outcome"
    return None


def _extract_error_type(error: str) -> str:
    """Pull the ``[Type]`` prefix off an executor error string.

    Executor code prefixes error strings with the exception class name so
    ``last_error_type`` survives a round-trip through Redis. Round-trip
    is lossy by design — the type is used only for logging/categorisation,
    not for retry decisions — so an unparseable error becomes empty.
    """
    if error.startswith("[") and "]" in error:
        return error[1 : error.index("]")]
    return ""


__all__ = [
    "IdempotencyOutcome",
    "IdempotencyState",
    "IdempotencyStore",
    "make_idempotency_key",
]
