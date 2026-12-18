"""
BrsApi Budget Governor
======================

A supervisor that prevents the BrsApi key from getting blocked AGAIN.

The in-process :class:`~brsapi.rate_limiter.RateLimiter` enforces the daily
and 5-minute caps, but its counters live in memory only. In a multi-replica
Swarm or after a restart every process starts with a fresh budget — which is
exactly how the account exceeded the real plan cap (~5,000/day), hit 19k and
got blocked.

``BrsApiBudgetGovernor`` closes that gap by making the global counters
PERSISTENT and SHARED across processes/restarts:

  1. **AIO daily counter** — Redis ``INCRBY`` (atomic across processes) keyed by
     the Tehran calendar date, TTL until Tehran midnight + slack. Falls back
     to a JSON file (``json/brsapi/budget_state.json``). A production
     governor fails closed if neither persistent backend is available. All
     AIO endpoints debit this counter; only the Market_CGCC paths are kept in
     a separate provider bucket and do not debit AIO.
  2. **5-min window** — Redis sorted set of request timestamps (pruned
     sliding window) shared by every process. Falls back to the in-process
     limiter window.
  3. **Block state** — an HTTP 302 heavy-file redirect (the server's "you are
     over quota" signal) arms a cooldown during which EVERY live call is
     rejected fast; the block clears only after the cooldown elapses AND the
     server answers HTTP 200.

It layers on top of the existing ``RateLimiter`` (which keeps the per-category
token buckets + threshold notifications) and seeds the limiter's in-memory
daily count from persistence so a restarted process does NOT get a fresh
budget.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from logging import getLogger
from pathlib import Path
from typing import Any, Literal

from brsapi.rate_limiter import (
    DEFAULT_GLOBAL_5MIN_LIMIT,
    DEFAULT_GLOBAL_DAILY_LIMIT,
    RateLimitExhaustedError,
)

logger = getLogger(__name__)

TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))
FIVE_MINUTES_SECONDS = 300
MIN_REQUEST_SPACING_SECONDS = 0.35
# Market_CGCC is a separate allowance from AIO.  Each of these three
# endpoints has its own 1,500-request daily bucket; they must never share one
# counter with each other or with the AIO counter.
_MARKET_CGCC_PATHS = frozenset({
    "/market/commodity.php",
    "/market/cryptocurrency.php",
    "/market/gold_currency.php",
})

_COMMODITY_PATH = "/market/commodity.php"
# BrsApi states that Market_CGCC is outside the AIO package.  Do not classify
# TSETMC AllSymbols/Index as free: they are still part of the AIO ceiling.
_FREE_ENDPOINTS = _MARKET_CGCC_PATHS
_COMMODITY_DAILY_LIMIT = 1500


def _market_cgcc_key(endpoint: str) -> str:
    """Return a stable Redis/file key suffix for one Market_CGCC endpoint."""
    return endpoint.casefold().strip("/").replace("/", "_").replace(".", "_")

# Keep the daily key alive ~1h past Tehran midnight (safety slack).
_DAY_TTL_SLACK = 3600
# The 5-min sorted set never needs to live longer than one window.
_5MIN_TTL = 600
# Upper bound for a single Redis connect attempt during lazy init.
_REDIS_CONNECT_TIMEOUT = 2.0
# After a failed connect, do not retry Redis for a while (avoids a 2s stall
# on EVERY new client instance when Redis is down — e.g. in unit tests).
_REDIS_RETRY_INTERVAL = 60.0

# Both shared counters are tested and reserved in the same Redis transaction.
# Negative codes: -1 daily, -2 rolling window, -3 302 cooldown,
# -4 dispatch spacing, -5 upstream request hold, -6 commodity daily cap.
_RESERVE_DAILY_LUA = """
redis.replicate_commands()
local redis_time = redis.call('TIME')
local now = tonumber(redis_time[1]) + tonumber(redis_time[2]) / 1000000
local raw_block = redis.call('GET', KEYS[3])
if raw_block and tonumber(cjson.decode(raw_block)['blocked_until'] or '0') > now then
    return -3
end
local quota_until = tonumber(redis.call('GET', KEYS[5]) or '0')
if quota_until > now then
    return -5
end
local current = tonumber(redis.call('GET', KEYS[1]) or '0')
local requested = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
local charge_daily = ARGV[9] ~= '1'
local market_cgcc = ARGV[8] == '1'
-- A legacy aggregate key may exist from the old shared-counter format.  Using
-- it as a floor for every endpoint is conservative and prevents a migration
-- from silently overspending one of the newly independent buckets.
local market_cgcc_used = tonumber(redis.call('GET', KEYS[7]) or redis.call('GET', KEYS[4]) or '0')
if market_cgcc and market_cgcc_used + requested > tonumber(ARGV[11]) then
    return -6
end
if charge_daily and current + requested > limit then
    return -1
end
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now - 300)
if redis.call('ZCARD', KEYS[2]) + requested > tonumber(ARGV[5]) then
    return -2
end
local latest = redis.call('ZREVRANGE', KEYS[2], 0, 0, 'WITHSCORES')
if #latest > 0 and now - tonumber(latest[2]) < tonumber(ARGV[4]) then
    return -4
end
local new_value = current
if charge_daily then
    new_value = redis.call('INCRBY', KEYS[1], requested)
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]))
else
    redis.call('INCRBY', KEYS[6], requested)
    redis.call('EXPIRE', KEYS[6], tonumber(ARGV[3]))
end
if market_cgcc then
    redis.call('SET', KEYS[7], market_cgcc_used + requested, 'EX', tonumber(ARGV[3]))
end
if ARGV[8] == '1' then
    redis.call('INCRBY', KEYS[4], requested)
    redis.call('EXPIRE', KEYS[4], tonumber(ARGV[3]))
end
for i = 1, requested do
    redis.call('ZADD', KEYS[2], now, ARGV[6] .. ':' .. i)
end
redis.call('EXPIRE', KEYS[2], tonumber(ARGV[7]))
return new_value
"""

_REPORT_RATE_HOLD_LUA = """
redis.replicate_commands()
local redis_time = redis.call('TIME')
local now = tonumber(redis_time[1]) + tonumber(redis_time[2]) / 1000000
local previous = tonumber(redis.call('GET', KEYS[1]) or '0')
local target = math.max(previous, now + tonumber(ARGV[1]))
redis.call('SET', KEYS[1], tostring(target), 'EX', math.ceil(target - now) + 1)
return tostring(target)
"""

_LAST_REDIS_ATTEMPT_AT = 0.0

# Default state file lives next to the other brsapi runtime files.
DEFAULT_STATE_FILE = Path(__file__).resolve().parent.parent / "json" / "brsapi" / "budget_state.json"


class BudgetBlockedError(Exception):
    """Raised when the key is in the post-302 cooldown — reject the request fast.

    Failing fast here (instead of issuing the HTTP call) is what stops a job
    cascade from hammering an account the server already flagged as over
    quota.
    """


class BudgetPersistenceUnavailableError(BudgetBlockedError):
    """Raised when a production governor cannot persist the shared quota."""


class BudgetSoftRejectError(RateLimitExhaustedError):
    """Raised for non-critical traffic once daily usage passes the soft ceiling.

    Subclasses :class:`~brsapi.rate_limiter.RateLimitExhaustedError` so every
    caller that already treats budget exhaustion as a fast failure keeps
    working, while still being distinguishable for logging and tests.
    """


@dataclass
class _BlockState:
    """Server-side block signal (302 heavy-file redirect) state."""

    blocked_until: float = 0.0          # epoch seconds; 0 = not blocked
    last_302_at: float = 0.0            # epoch seconds
    last_302_location: str = ""
    count: int = 0                      # 302s observed since last clear


class BrsApiBudgetGovernor:
    """Persistent, cross-process budget governor for the BrsApi key.

    Usage::

        from brsapi.budget import get_budget_governor

        governor = get_budget_governor()
        await governor.acquire("tsetmc", endpoint="/Tsetmc/Symbol.php")

    The governor is also wired into :class:`brsapi.client.BrsApiClient`
    automatically — ``fetch()`` pre-checks the budget/block state and the
    client reports HTTP 302/200 results back so the cooldown stays current.
    """

    def __init__(
        self,
        rate_limiter: Any | None = None,
        daily_limit: int | None = None,
        five_min_limit: int | None = None,
        redis_client: Any | None = None,
        state_file: str | Path | None = None,
        block_cooldown: float | None = None,
        redis_prefix: str | None = None,
        fail_fast: bool | None = None,
        persist: bool = True,
        usage_recorder: Any | None = None,
        warn_pct: int | None = None,
        soft_reject_pct: int | None = None,
    ) -> None:
        from brsapi.config import settings as brsapi_settings
        from brsapi.rate_limiter import get_rate_limiter

        self._limiter = rate_limiter or get_rate_limiter()
        self._usage_recorder = usage_recorder  # optional reporting sink
        self._daily_limit = min(
            DEFAULT_GLOBAL_DAILY_LIMIT,
            daily_limit if daily_limit is not None else self._limiter._daily_limit,
        )
        self._five_min_limit = min(
            DEFAULT_GLOBAL_5MIN_LIMIT,
            five_min_limit if five_min_limit is not None else self._limiter._five_min_limit,
        )
        self._fail_fast = (
            self._limiter._fail_fast if fail_fast is None else fail_fast
        )

        self._persist = persist
        self._redis: Any = redis_client
        self._redis_prefix = redis_prefix or brsapi_settings.budget_redis_prefix
        self._warn_pct = warn_pct if warn_pct is not None else brsapi_settings.budget_warn_pct
        self._soft_reject_pct = (
            soft_reject_pct if soft_reject_pct is not None
            else brsapi_settings.budget_soft_reject_pct
        )
        self._warned_on = ""           # Tehran date of the last budget warning
        self._block_cooldown = (
            block_cooldown if block_cooldown is not None
            else float(brsapi_settings.budget_block_cooldown_seconds)
        )
        self._state_file = Path(state_file or brsapi_settings.budget_state_file or DEFAULT_STATE_FILE)
        self._backend_mode = (
            "redis" if redis_client is not None else
            "file" if state_file is not None else brsapi_settings.budget_backend
        )

        self._lock = asyncio.Lock()
        self._initialized = False
        self._init_error: str | None = None
        self._backend = "none"  # "redis" | "file" | "memory"
        self._persistence_unavailable = False

        # In-memory fallbacks / mirrors
        self._block = _BlockState()
        self._rate_limit_until = 0.0
        self._last_memory_dispatch: float | None = None
        self._memory_cgcc_date = ""
        self._memory_cgcc_count = 0
        self._memory_cgcc_counts: dict[str, int] = {}
        self._memory_free_count = self._memory_commodity_count = 0

    # ── Tehran time helpers ──────────────────────────────

    @staticmethod
    def _tehran_today() -> str:
        return datetime.now(TEHRAN_TZ).strftime("%Y-%m-%d")

    @staticmethod
    def _seconds_to_midnight() -> float:
        now = datetime.now(TEHRAN_TZ)
        midnight = (now + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return (midnight - now).total_seconds()

    # ── Initialization ───────────────────────────────────

    async def initialize(self) -> None:
        """Connect the persistence backend and seed local counters.

        Safe to call repeatedly (idempotent). Called lazily by every public
        method, so constructing the governor does no I/O.
        """
        if self._initialized:
            return
        async with self._lock:
            if self._initialized:
                return
            try:
                if self._persist:
                    choice = self._backend_mode
                    if self._redis is None and choice != "file":
                        self._redis = await self._connect_redis()
                    if choice == "auto":
                        choice = await asyncio.to_thread(self._choose_local_backend, self._redis is not None)
                    if (
                        choice == "redis"
                        and self._redis is None
                        and self._backend_mode == "auto"
                        and await asyncio.to_thread(self._try_load_file)
                    ):
                        # A previous auto-mode run may have pinned Redis in
                        # the state file.  Keep the same persisted counter on
                        # this host during a temporary Redis outage instead
                        # of falling to an independent process-memory budget.
                        self._backend = "file"
                        logger.warning(
                            "BrsApi Redis unavailable; using the existing file budget state in auto mode"
                        )
                    elif choice == "redis" and self._redis is not None:
                        self._backend = "redis"
                        await self._load_block_redis()
                    elif choice == "file" and await asyncio.to_thread(self._try_load_file):
                        self._backend = "file"
                    else:
                        self._backend = "memory"
                        self._persistence_unavailable = True
                        logger.error(
                            "BrsApi persistent budget backend (%s) unavailable; live calls blocked",
                            choice,
                        )
                else:
                    self._backend = "memory"
            except Exception as exc:  # noqa: BLE001
                self._init_error = str(exc)
                self._backend = "memory"
                self._persistence_unavailable = bool(self._persist)
                logger.error(
                    "BrsApi budget governor init failed (%s). Live calls will be "
                    "blocked until a persistent budget backend is available.",
                    exc,
                )
            await self._seed_limiter_from_persisted()
            self._initialized = True

    async def _ensure_initialized(self) -> None:
        if not self._initialized:
            await self.initialize()

    def _ensure_live_budget_backend(self) -> None:
        """Prevent production requests when the shared quota cannot persist."""
        if self._persist and (
            self._persistence_unavailable or self._backend == "memory"
        ):
            raise BudgetPersistenceUnavailableError(
                "BrsApi live calls blocked: persistent budget backend unavailable"
            )

    async def _connect_redis(self) -> Any | None:
        global _LAST_REDIS_ATTEMPT_AT
        now = time.time()
        if now - _LAST_REDIS_ATTEMPT_AT < _REDIS_RETRY_INTERVAL:
            return None
        # Reuse the app-wide cache client when it is already connected.
        with contextlib.suppress(Exception):
            from core.cache import get_cache

            cache = get_cache()
            if cache.is_connected and cache.client is not None:
                return cache.client
        try:
            import redis.asyncio as aioredis

            from core.config import settings as core_settings

            client = aioredis.from_url(core_settings.redis_url, decode_responses=True)
            await asyncio.wait_for(client.ping(), timeout=_REDIS_CONNECT_TIMEOUT)
            return client
        except Exception as exc:  # noqa: BLE001
            _LAST_REDIS_ATTEMPT_AT = time.time()
            logger.debug("BrsApi budget governor: Redis unavailable (%s)", exc)
            return None

    async def _seed_limiter_from_persisted(self) -> None:
        """Keep the in-memory limiter in sync so a restarted process does not
        get a fresh budget. Only ever moves the count UP.

        Reads the persisted count from the ACTIVE backend (Redis key or the
        file mirror) so the limiter's threshold notifications (80/90/95/100%)
        and its local fail-fast gate reflect the GLOBAL usage, not just this
        process's.
        """
        if self._backend == "memory":
            return
        today = self._tehran_today()
        if self._limiter._daily_date == today:
            return
        persisted = self._persisted_daily_sync()
        if self._backend == "redis" and self._redis is not None:
            with contextlib.suppress(Exception):
                val = await self._redis.get(f"{self._redis_prefix}:daily:{today}")
                if val is not None:
                    persisted = int(val)
        self._limiter._daily_count = max(self._limiter._daily_count, persisted)
        self._limiter._daily_date = today

    def _persisted_daily_sync(self) -> int:
        """Local (non-Redis) persisted daily count — file mirror, else 0."""
        return int(getattr(self, "_file_daily_count", 0) or 0)

    # ── File fallback ────────────────────────────────────

    @contextlib.contextmanager
    def _file_lock(self) -> Iterator[None]:
        """Hold an OS lock on a stable sidecar, never on the replaced JSON."""
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self._state_file.with_name(self._state_file.name + ".lock")
        with lock_path.open("a+b") as lock:
            lock.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)

    def _read_file(self) -> dict[str, Any]:
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict):
            raise ValueError("invalid budget state")
        return data

    def _choose_local_backend(self, redis_available: bool) -> Literal["redis", "file"]:
        """Pin auto mode for local workers so cache outages never reset quota."""
        with self._file_lock():
            raw = self._read_file()
            pinned = raw.get("backend")
            if pinned in ("redis", "file"):
                return pinned
            if pinned is not None:
                raise ValueError("invalid pinned budget backend")
            # Retain counters from the existing legacy JSON where present.
            choice = "redis" if redis_available and self._file_used(raw) == 0 else "file"
            raw["backend"] = choice
            self._write_file(raw)
            return choice

    def _try_load_file(self) -> bool:
        try:
            with self._file_lock():
                raw = self._read_file()
            self._file_daily_count = self._file_used(raw)
            self._rate_limit_until = float(raw.get("rate_limit_until", 0))
            b = raw.get("block") or {}
            self._block = _BlockState(
                blocked_until=float(b.get("blocked_until", 0) or 0),
                last_302_at=float(b.get("last_302_at", 0) or 0),
                last_302_location=str(b.get("last_302_location", "")),
                count=int(b.get("count", 0) or 0),
            )
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("BrsApi budget governor: state file load failed (%s)", exc)
            return False

    def _file_used(self, raw: dict[str, Any], today: str | None = None) -> int:
        count = int(raw.get("count", 0) or 0) if raw.get("date") == (today or self._tehran_today()) else 0
        if count < 0:
            raise ValueError("negative persisted budget counter")
        return count

    def _write_file(self, data: dict[str, Any]) -> None:
        tmp = self._state_file.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as dest:
            json.dump(data, dest, ensure_ascii=False)
            dest.flush()
            os.fsync(dest.fileno())
        tmp.replace(self._state_file)

    def _persist_file(self) -> None:
        with self._file_lock():
            raw = self._read_file()
            raw["block"] = {
                "blocked_until": self._block.blocked_until,
                "last_302_at": self._block.last_302_at,
                "last_302_location": self._block.last_302_location,
                "count": self._block.count,
            }
            self._write_file(raw)

    def _reserve_file(self, tokens: int, endpoint: str) -> tuple[int, float]:
        with self._file_lock():
            raw = self._read_file()
            now = time.time()
            today = self._tehran_today()
            used = self._file_used(raw, today)
            if float((raw.get("block") or {}).get("blocked_until", 0)) > now:
                raise BudgetBlockedError("BrsApi key in persisted cooldown")
            if float(raw.get("rate_limit_until", 0)) > now:
                return -5, 0.0
            free = endpoint in _FREE_ENDPOINTS
            commodity = endpoint == _COMMODITY_PATH
            same_day = raw.get("date") == today
            free_used = int(raw.get("free_daily_count", 0)) if same_day else 0
            legacy_cgcc_used = int(raw.get("market_cgcc_count", 0)) if same_day else 0
            persisted_counts = raw.get("market_cgcc_counts") if same_day else {}
            if not isinstance(persisted_counts, dict):
                persisted_counts = {}
            endpoint_key = _market_cgcc_key(endpoint)
            # If the new per-endpoint map exists, a missing endpoint is a new
            # bucket and starts at zero.  Only legacy state without that map
            # falls back to the old aggregate counter.
            endpoint_used = int(
                persisted_counts.get(endpoint_key, 0)
                if isinstance(raw.get("market_cgcc_counts"), dict)
                else legacy_cgcc_used
            )
            if market_cgcc := endpoint in _MARKET_CGCC_PATHS:
                if endpoint_used + tokens > _COMMODITY_DAILY_LIMIT:
                    return -6, 0.0
            commodity_used = int(
                persisted_counts.get(_market_cgcc_key(_COMMODITY_PATH), 0)
                if isinstance(raw.get("market_cgcc_counts"), dict)
                else raw.get("commodity_daily_count", legacy_cgcc_used) or 0
            ) if same_day else 0
            if commodity and commodity_used + tokens > _COMMODITY_DAILY_LIMIT:
                return -6, 0.0
            if not free and used + tokens > self._daily_limit:
                return -1, 0.0
            window = sorted(t for t in raw.get("5min", []) if now - FIVE_MINUTES_SECONDS < t)
            if len(window) + tokens > self._five_min_limit:
                return -2, window[0] + FIVE_MINUTES_SECONDS - now if window else 1.0
            if window:
                spacing = window[-1] + MIN_REQUEST_SPACING_SECONDS - now
                if spacing > 0:
                    return -4, spacing
            cgcc_used = legacy_cgcc_used
            counts = dict(persisted_counts)
            if market_cgcc:
                counts[endpoint_key] = endpoint_used + tokens
            raw.update({
                "date": today,
                "count": used + (0 if free else tokens),
                "free_daily_count": free_used + (tokens if free else 0),
                "commodity_daily_count": commodity_used + (tokens if commodity else 0),
                "5min": window + [now] * tokens,
                "market_cgcc_count": cgcc_used + (tokens if market_cgcc else 0),
                "market_cgcc_counts": counts,
            })
            self._write_file(raw)
            return int(raw["count"]), 0.0

    def _persist_file_rate_hold(self, until: float) -> float:
        with self._file_lock():
            raw = self._read_file()
            until = max(until, float(raw.get("rate_limit_until", 0)))
            raw["rate_limit_until"] = until
            self._write_file(raw)
            return until

    def _file_stats(self) -> tuple[int, int, int, int, int, dict[str, int]]:
        with self._file_lock():
            raw = self._read_file()
            now = time.time()
            same_day = raw.get("date") == self._tehran_today()
            legacy = int(raw.get("market_cgcc_count", 0)) if same_day else 0
            counts = raw.get("market_cgcc_counts") if same_day else {}
            if not isinstance(counts, dict):
                counts = {}
            normalized = {
                path: int(counts.get(_market_cgcc_key(path), 0) or 0)
                for path in _MARKET_CGCC_PATHS
            } if isinstance(raw.get("market_cgcc_counts"), dict) else dict.fromkeys(_MARKET_CGCC_PATHS, legacy)
            commodity = normalized.get(_COMMODITY_PATH, legacy)
            return (
                self._file_used(raw),
                sum(t > now - FIVE_MINUTES_SECONDS for t in raw.get("5min", [])),
                legacy,
                int(raw.get("free_daily_count", 0)) if same_day else 0,
                commodity,
                normalized,
            )

    # ── Block state (302 heavy-file redirect) ────────────

    def _is_blocked_now(self) -> bool:
        return time.time() < self._block.blocked_until

    def _reject_local_rate_hold(self) -> None:
        if time.time() < self._rate_limit_until:
            raise RateLimitExhaustedError("BrsApi upstream rate-limit hold still active")

    def _block_message(self) -> str:
        remain = max(0.0, self._block.blocked_until - time.time())
        loc = self._block.last_302_location or "heavy-file redirect"
        return (
            f"BrsApi key in 302-cooldown ({remain:.0f}s left, last redirect to {loc!r}) — "
            "server-side usage is above the plan threshold; requests rejected to "
            "protect the key"
        )

    async def _load_block_redis(self) -> None:
        if self._redis is None:
            return
        try:
            raw = await self._redis.get(f"{self._redis_prefix}:block")
            if raw:
                b = json.loads(raw)
                self._block = _BlockState(
                    blocked_until=float(b.get("blocked_until", 0) or 0),
                    last_302_at=float(b.get("last_302_at", 0) or 0),
                    last_302_location=str(b.get("last_302_location", "")),
                    count=int(b.get("count", 0) or 0),
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("BrsApi budget governor: block load failed (%s)", exc)

    async def _persist_block(self) -> None:
        # ING-14: "memory" backend has no persistence — block state is in-process
        # only and is lost on restart.  A 302 cooldown active at process exit will
        # not be restored on the next start, allowing the new process to make live
        # calls immediately even if the server is still over-quota.  To preserve
        # block state across restarts, configure Redis (preferred) or file backend.
        if self._backend == "redis" and self._redis is not None:
            try:
                key = f"{self._redis_prefix}:block"
                payload = json.dumps(
                    {
                        "blocked_until": self._block.blocked_until,
                        "last_302_at": self._block.last_302_at,
                        "last_302_location": self._block.last_302_location,
                        "count": self._block.count,
                    }
                )
                await self._redis.set(key, payload)
                await self._redis.expire(key, int(self._block_cooldown) + 60)
            except Exception as exc:  # noqa: BLE001
                logger.debug("BrsApi budget governor: block persist failed (%s)", exc)
        elif self._backend == "file":
            self._persist_file()

    # ── Public API ───────────────────────────────────────

    async def check_allowed(
        self,
        category: str = "",
        endpoint: str = "",
        tokens: int = 1,
        fail_fast: bool | None = None,
        critical: bool = False,
    ) -> None:
        """Fail-fast pre-check before any live HTTP call.

        Raises :class:`BudgetBlockedError` when the key is in the 302 cooldown,
        or :class:`~brsapi.rate_limiter.RateLimitExhaustedError` when the
        (persisted) daily budget is gone. Passes when budget remains.
        """
        if fail_fast is None:
            fail_fast = self._fail_fast
        await self._ensure_initialized()
        self._ensure_live_budget_backend()

        if self._is_blocked_now():
            raise BudgetBlockedError(self._block_message())
        self._reject_local_rate_hold()

        if endpoint.casefold() in _FREE_ENDPOINTS:
            return
        used = await self._daily_used()
        if used + tokens > self._daily_limit:
            raise self._exhausted_error(used)
        if not fail_fast:
            return
        await self._gate_daily_usage(used, critical, endpoint)

        # Fast local gate via the in-process limiter (keeps the pre-existing
        # behaviour for callers that build a custom limiter).
        local = self._limiter.status()["global"]
        if local["daily_remaining"] <= 0:
            raise self._exhausted_error(local["daily_count"])

    async def _gate_daily_usage(self, used: int, critical: bool, endpoint: str) -> None:
        """Warn once a day past ``warn_pct``; shed non-critical load past ``soft_reject_pct``.

        The warn-once key is the Tehran date, so a long-running collector does
        not emit the same alert on every request but still gets a fresh one
        when the next day starts.
        """
        if self._daily_limit <= 0:
            return
        pct = used * 100 // self._daily_limit
        if pct < self._warn_pct:
            return

        today = self._tehran_today()
        if self._warned_on != today:
            self._warned_on = today
            logger.warning(
                "BrsApi budget at %d%% (%d/%d daily requests) — warning threshold "
                "is %d%%, non-critical traffic is rejected from %d%%",
                pct, used, self._daily_limit, self._warn_pct, self._soft_reject_pct,
            )

        if pct >= self._soft_reject_pct and not critical:
            raise BudgetSoftRejectError(
                f"BrsApi daily usage at {pct}% ({used}/{self._daily_limit}) — "
                f"non-critical request for {endpoint or 'unknown endpoint'} rejected "
                "to keep the key below the provider's block threshold"
            )

    def _exhausted_error(self, used: int) -> Exception:
        from brsapi.rate_limiter import RateLimitExhaustedError

        return RateLimitExhaustedError(
            f"BrsApi daily budget exhausted ({used}/{self._daily_limit}) — "
            "request rejected to protect the key"
        )

    async def acquire(
        self,
        category: str,
        tokens: int = 1,
        endpoint: str = "",
        fail_fast: bool | None = None,
        critical: bool = False,
    ) -> None:
        """Reserve every attempt, even when callers opt to wait for pacing."""
        if type(tokens) is not int or tokens < 1 or tokens > self._five_min_limit:
            raise ValueError("invalid BrsApi reservation size")
        if fail_fast is None:
            fail_fast = self._fail_fast
        await self._ensure_initialized()
        self._ensure_live_budget_backend()

        if self._is_blocked_now():
            raise BudgetBlockedError(self._block_message())
        self._reject_local_rate_hold()

        path = endpoint.casefold()
        free = path in _FREE_ENDPOINTS
        commodity = path == _COMMODITY_PATH
        if not free:
            used = await self._daily_used()
            if used + tokens > self._daily_limit:
                raise self._exhausted_error(used)
        if fail_fast and not free:
            await self._gate_daily_usage(used, critical, endpoint)

        market_cgcc = path in _MARKET_CGCC_PATHS
        if self._backend == "memory":
            # Test/custom-only backend. Protect the counter even when this
            # governor's limit is lower than the injected local limiter.
            async with self._lock:
                if not free:
                    used = await self._daily_used()
                    if used + tokens > self._daily_limit:
                        raise self._exhausted_error(used)
                today = self._tehran_today()
                if self._memory_cgcc_date != today:
                    self._memory_cgcc_date = today
                    self._memory_cgcc_count = 0
                    self._memory_cgcc_counts = {}
                    self._memory_free_count = self._memory_commodity_count = 0
                endpoint_key = _market_cgcc_key(path)
                endpoint_used = self._memory_cgcc_counts.get(endpoint_key, 0)
                if market_cgcc and endpoint_used + tokens > _COMMODITY_DAILY_LIMIT:
                    raise RateLimitExhaustedError("BrsApi commodity daily budget exhausted")
                await self._acquire_local(category, tokens, endpoint, free)
                if self._last_memory_dispatch is not None:
                    wait = self._last_memory_dispatch + MIN_REQUEST_SPACING_SECONDS - time.monotonic()
                    if wait > 0:
                        await asyncio.sleep(wait)
                self._last_memory_dispatch = time.monotonic()
                if free:
                    self._memory_free_count += tokens
                if commodity:
                    self._memory_commodity_count += tokens
                if market_cgcc:
                    self._memory_cgcc_count += tokens
                    self._memory_cgcc_counts[endpoint_key] = endpoint_used + tokens
        else:
            # Apply local pacing, then make the shared reservation as late as
            # possible. Failed, ambiguous or cancelled writes never send HTTP.
            await self._acquire_local(category, tokens, endpoint, free)
            while True:
                if self._is_blocked_now():
                    raise BudgetBlockedError(self._block_message())
                self._reject_local_rate_hold()
                try:
                    if self._backend == "redis":
                        reserved, wait = await self._reserve_daily(tokens, path)
                    else:
                        reserved, wait = await asyncio.to_thread(self._reserve_file, tokens, path)
                except BudgetBlockedError:
                    raise
                except Exception as exc:
                    raise BudgetPersistenceUnavailableError(
                        "BrsApi live calls blocked: shared budget reservation failed"
                    ) from exc

                if reserved == -4:
                    await asyncio.sleep(max(wait, 0.001))
                    continue
                if reserved == -5:
                    raise RateLimitExhaustedError("BrsApi upstream rate-limit hold still active")
                if reserved == -3:
                    raise BudgetBlockedError("BrsApi key in persisted cooldown")
                if reserved == -6:
                    raise RateLimitExhaustedError("BrsApi commodity daily budget exhausted")
                if reserved == -1:
                    raise self._exhausted_error(await self._daily_used())
                if reserved != -2:
                    break
                if fail_fast:
                    raise RateLimitExhaustedError("BrsApi 5-min window full - request rejected")
                await asyncio.sleep(min(max(wait, 0.1), 10.0))

        # Reporting sink — never let it break the request path.
        if not free and self._usage_recorder is not None:
            try:
                self._usage_recorder.record_used(tokens)
            except Exception as exc:  # noqa: BLE001
                logger.debug("BrsApi budget governor: usage recorder failed (%s)", exc)

    async def _acquire_local(self, category: str, tokens: int, endpoint: str, free: bool) -> None:
        if free:
            await self._limiter.acquire(category, tokens=tokens, endpoint=endpoint, fail_fast=True, charge_daily=False)
        else:
            await self._limiter.acquire(category, tokens=tokens, endpoint=endpoint, fail_fast=True)

    async def _reserve_daily(self, tokens: int, endpoint: str) -> tuple[int, float]:
        now = time.time()
        today = self._tehran_today()
        key = f"{self._redis_prefix}:daily:{today}"
        window = f"{self._redis_prefix}:5min"
        cgcc_key = f"{self._redis_prefix}:market-cgcc:{today}"
        endpoint_cgcc_key = (
            f"{self._redis_prefix}:market-cgcc:{_market_cgcc_key(endpoint)}:{today}"
        )
        ttl = int(self._seconds_to_midnight()) + _DAY_TTL_SLACK
        value = int(await self._redis.eval(
            _RESERVE_DAILY_LUA, 7, key, window, f"{self._redis_prefix}:block", cgcc_key,
            f"{self._redis_prefix}:rate-hold", f"{self._redis_prefix}:free:{today}",
            endpoint_cgcc_key,
            str(tokens), str(self._daily_limit), str(ttl), str(MIN_REQUEST_SPACING_SECONDS),
            str(self._five_min_limit), uuid.uuid4().hex, str(_5MIN_TTL),
            "1" if endpoint in _MARKET_CGCC_PATHS else "0",
            "1" if endpoint in _FREE_ENDPOINTS else "0",
            "1" if endpoint == _COMMODITY_PATH else "0",
            str(_COMMODITY_DAILY_LIMIT),
        ))
        if value == -4:
            return value, MIN_REQUEST_SPACING_SECONDS
        if value != -2:
            return value, 0.0
        oldest = await self._redis.zrange(window, 0, 0, withscores=True)
        return value, (float(oldest[0][1]) + FIVE_MINUTES_SECONDS - now) if oldest else 1.0

    async def _daily_used(self) -> int:
        try:
            if self._backend == "redis" and self._redis is not None:
                val = await self._redis.get(f"{self._redis_prefix}:daily:{self._tehran_today()}")
                return int(val) if val is not None else 0
            if self._backend == "file":
                used, *_ = await asyncio.to_thread(self._file_stats)
                return used
            return int(self._limiter.status()["global"]["daily_count"])
        except Exception as exc:
            raise BudgetPersistenceUnavailableError(
                "BrsApi live calls blocked: shared budget counter unreadable"
            ) from exc

    async def report_rate_limit(self, seconds: float) -> None:
        """Hold future app requests across workers; independent of HTTP 302 blocks."""
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("invalid upstream quota hold")
        await self._ensure_initialized()
        self._rate_limit_until = max(self._rate_limit_until, time.time() + seconds)
        if self._backend == "redis" and self._redis is not None:
            value = await self._redis.eval(
                _REPORT_RATE_HOLD_LUA, 1, f"{self._redis_prefix}:rate-hold", str(seconds)
            )
            self._rate_limit_until = max(self._rate_limit_until, float(value))
        elif self._backend == "file":
            end = await asyncio.to_thread(self._persist_file_rate_hold, self._rate_limit_until)
            self._rate_limit_until = max(self._rate_limit_until, end)

    async def report_302(self, location: str = "") -> None:
        """Record an HTTP 302 heavy-file redirect (server over-quota signal).

        Arms the cooldown: every live call is rejected fast until the cooldown
        elapses AND the server answers 200 again.
        """
        await self._ensure_initialized()
        now = time.time()
        self._block.blocked_until = now + self._block_cooldown
        self._block.last_302_at = now
        self._block.last_302_location = location
        self._block.count += 1
        await self._persist_block()
        if self._usage_recorder is not None:
            try:
                self._usage_recorder.record_block(location)
            except Exception as exc:  # noqa: BLE001
                logger.debug("BrsApi budget governor: usage recorder block failed (%s)", exc)
        logger.warning(
            "BrsApi 302 detected (redirect to %r) — budget governor rejects live "
            "calls for %.0fs to protect the key",
            location,
            self._block_cooldown,
        )

    async def report_ok(self) -> None:
        """Record an HTTP 200. Clears the block once the cooldown has elapsed."""
        await self._ensure_initialized()
        if not self._is_blocked_now() and self._block.count > 0:
            # Cooldown elapsed (or never armed) and the server answered 200 →
            # the key is usable again; reset the block record.
            self._block = _BlockState()
            await self._persist_block()
            logger.info("BrsApi budget governor: block cleared (HTTP 200 after cooldown)")

    async def is_blocked(self) -> bool:
        await self._ensure_initialized()
        return self._is_blocked_now()

    async def available_daily(self) -> int:
        """Persisted daily budget still available for today."""
        await self._ensure_initialized()
        return max(0, self._daily_limit - await self._daily_used())

    async def stats(self) -> dict[str, Any]:
        """Full monitoring snapshot of the governor."""
        await self._ensure_initialized()
        used = await self._daily_used()
        blocked = self._is_blocked_now()

        market_cgcc_used = free_used = commodity_used = 0
        market_cgcc_counts: dict[str, int] = dict.fromkeys(_MARKET_CGCC_PATHS, 0)
        if self._backend == "redis" and self._redis is not None:
            try:
                today = self._tehran_today()
                market_cgcc_used = int(await self._redis.get(
                    f"{self._redis_prefix}:market-cgcc:{today}"
                ) or 0)
                free_used = int(await self._redis.get(f"{self._redis_prefix}:free:{today}") or 0)
                for path in _MARKET_CGCC_PATHS:
                    endpoint_value = await self._redis.get(
                        f"{self._redis_prefix}:market-cgcc:{_market_cgcc_key(path)}:{today}"
                    )
                    market_cgcc_counts[path] = (
                        int(endpoint_value) if endpoint_value is not None else market_cgcc_used
                    )
                commodity_used = market_cgcc_counts[_COMMODITY_PATH]
                window = int(await self._redis.zcard(f"{self._redis_prefix}:5min") or 0)
            except Exception:  # noqa: BLE001
                window = len(self._limiter._5min_window)
        elif self._backend == "file":
            _, window, market_cgcc_used, free_used, commodity_used, market_cgcc_counts = await asyncio.to_thread(self._file_stats)
        else:
            window = len(self._limiter._5min_window)
            if self._memory_cgcc_date == self._tehran_today():
                market_cgcc_used = self._memory_cgcc_count
                free_used = self._memory_free_count
                commodity_used = self._memory_commodity_count
                market_cgcc_counts = {
                    path: self._memory_cgcc_counts.get(_market_cgcc_key(path), 0)
                    for path in _MARKET_CGCC_PATHS
                }

        def _iso(ts: float) -> str | None:
            return datetime.fromtimestamp(ts, tz=TEHRAN_TZ).isoformat() if ts else None

        return {
            "governor": {
                "backend": self._backend,
                "initialized": self._initialized,
                "init_error": self._init_error,
            },
            "global": {
                "daily_count": used,
                "daily_limit": self._daily_limit,
                "daily_remaining": max(0, self._daily_limit - used),
                "daily_used_pct": round(used / self._daily_limit * 100, 1) if self._daily_limit else 0.0,
                "daily_date": self._tehran_today(),
                "5min_count": window,
                "5min_limit": self._five_min_limit,
                "min_dispatch_spacing_ms": int(MIN_REQUEST_SPACING_SECONDS * 1000),
                "market_cgcc_daily_count": market_cgcc_used,
                "free_daily_count": free_used,
                "commodity_daily_count": commodity_used,
                "commodity_daily_limit": _COMMODITY_DAILY_LIMIT,
                "market_cgcc_counts": market_cgcc_counts,
                "market_cgcc_daily_limit": _COMMODITY_DAILY_LIMIT,
            },
            "block": {
                "blocked": blocked,
                "blocked_until": _iso(self._block.blocked_until) if blocked else None,
                "last_302_at": _iso(self._block.last_302_at),
                "last_302_location": self._block.last_302_location,
                "302_count": self._block.count,
                "upstream_rate_hold_until": _iso(self._rate_limit_until)
                if self._rate_limit_until > time.time() else None,
                "cooldown_seconds": self._block_cooldown,
            },
            "limiter": self._limiter.status(),
        }


# ── Global singleton ─────────────────────────────────

_governor: BrsApiBudgetGovernor | None = None


def get_budget_governor() -> BrsApiBudgetGovernor:
    """Return the process-wide budget governor (persistent backend).

    The shared usage recorder is attached so granted requests and 302 blocks
    feed the ``brsapi_daily_usage`` report table (admin panel).
    """
    global _governor
    if _governor is None:
        _governor = BrsApiBudgetGovernor()
        try:
            from brsapi.usage_recorder import get_usage_recorder

            _governor._usage_recorder = get_usage_recorder()
        except Exception as exc:  # noqa: BLE001
            logger.debug("BrsApi budget governor: usage recorder attach failed (%s)", exc)
    return _governor
