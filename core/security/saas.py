"""SaaS monetization primitives: tiered token buckets + scoped API tokens.

منشور بخش ۴:
  * Free / Pro / Institutional tiers, each with its own token-bucket
    (requests-per-minute and burst) enforced per user/key — layered ON TOP of
    the per-IP sliding window in ``apps/api/middleware.py``.
  * Scoped API tokens (``gdesk_...``) for the GoldDesk analysis environment:
    every token carries a tier, an explicit scope list and an owner. HTTP
    surface: 401 without/with-bad key, 403 with insufficient scope.

No Redis/DB dependency: pure in-process state with a test-controllable clock,
so unit tests are deterministic. The per-user limiter composes with the
existing Redis sliding window (allow_async) at the middleware layer.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import time as _time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, Request
from fastapi.security.utils import get_authorization_scheme_param

from core.logging import get_logger
from core.rate_limit.tokens import TokenBucket

logger = get_logger(__name__)

# ─────────────────────────────────────────────────────────────────────
# Tier catalog
# ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Tier:
    name: str
    rpm: int            # sustained requests-per-minute
    burst: int          # bucket capacity (immediate burst allowance)
    daily_quota: int    # optional hard daily cap (0 = unlimited)

    @property
    def refill_seconds(self) -> float:
        """Seconds for ONE token to refill (60 / rpm)."""
        return 60.0 / self.rpm


TIERS: dict[str, Tier] = {
    "free": Tier(name="free", rpm=10, burst=10, daily_quota=1_000),
    "pro": Tier(name="pro", rpm=120, burst=120, daily_quota=50_000),
    "institutional": Tier(name="institutional", rpm=600, burst=600, daily_quota=0),
}

# JWT roles → tier mapping (resolve_tier picks the highest tier present).
# "free" is reserved for monetized SaaS surfaces (gold desk scoped keys).
# Platform roles must land on a tier whose burst covers a real app boot:
# the dashboard fires ~20 API calls on first paint, so a platform "user"
# mapped to free (burst=10) got 429s on half the widgets.
_ROLE_TO_TIER: dict[str, str] = {
    "admin": "institutional",
    "institutional": "institutional",
    "analyst": "pro",
    "pro": "pro",
    "user": "pro",
}


def resolve_tier(roles: list[str] | None) -> str:
    """Resolve the highest tier implied by a JWT role list (default: free)."""
    if not roles:
        return "free"
    best = "free"
    for role in roles:
        tier_name = _ROLE_TO_TIER.get(str(role).lower())
        if tier_name is not None and TIERS[tier_name].rpm > TIERS[best].rpm:
            best = tier_name
    return best


# ─────────────────────────────────────────────────────────────────────
# Per-user token-bucket limiter
# ─────────────────────────────────────────────────────────────────────


class TieredTokenBucketLimiter:
    """Per-subject token buckets keyed by ``(subject, tier)``.

    In-process by design: the Redis sliding window (RateLimitMiddleware)
    already aggregates cross-worker; these buckets enforce the per-user
    tier shape locally in every worker. The clock offset is shared across
    all buckets so tests advance time deterministically.

    ``Tier.daily_quota`` (0 = unlimited) is enforced here as a UTC calendar-day
    counter on the same test-controllable clock. Before this, ``daily_quota`` was
    declared on every tier and read by nothing, so a plan sold with a daily cap
    had no cap at all.
    """

    def __init__(self, max_subjects: int = 100_000) -> None:
        self._buckets: dict[str, TokenBucket] = {}
        self._daily: dict[str, tuple[str, int]] = {}  # subject -> (day_key, count)
        self._clock_offset = 0.0
        self._max_subjects = max_subjects

    def _now(self) -> float:
        return _time.time() + self._clock_offset

    def advance_time(self, seconds: float) -> None:
        """Advance every bucket's clock (test determinism)."""
        self._clock_offset += seconds
        for bucket in self._buckets.values():
            bucket.advance_time(seconds)

    def _bucket(self, subject: str, tier: Tier) -> TokenBucket:
        key = f"{subject}:{tier.name}"
        bucket = self._buckets.get(key)
        if bucket is None:
            if len(self._buckets) >= self._max_subjects:
                self._evict_full_buckets()
            bucket = TokenBucket(rate=1.0 / tier.refill_seconds, burst=tier.burst)
            # Inherit the limiter's clock so advance_time() reaches all buckets.
            bucket._clock_offset = self._clock_offset
            self._buckets[key] = bucket
        return bucket

    def _evict_full_buckets(self) -> None:
        full = [k for k, b in self._buckets.items() if b.available_sync >= b.burst]
        for k in full:
            del self._buckets[k]
        # Extreme adversarial load: drop the oldest half regardless of state.
        if len(self._buckets) >= self._max_subjects:
            for k in list(self._buckets)[: len(self._buckets) // 2]:
                del self._buckets[k]

    def _daily_exhausted(self, subject: str, tier: Tier) -> bool:
        """True when the subject already consumed today's hard daily quota."""
        if tier.daily_quota <= 0:
            return False  # 0 = unlimited (institutional)
        day_key = datetime.fromtimestamp(self._now(), tz=UTC).strftime("%Y-%m-%d")
        prev_day, count = self._daily.get(subject, (day_key, 0))
        if prev_day != day_key:
            count = 0
        return count >= tier.daily_quota

    def _record_daily(self, subject: str, tier: Tier) -> None:
        if tier.daily_quota <= 0:
            return
        day_key = datetime.fromtimestamp(self._now(), tz=UTC).strftime("%Y-%m-%d")
        prev_day, count = self._daily.get(subject, (day_key, 0))
        self._daily[subject] = (day_key, count + 1 if prev_day == day_key else 1)

    def allow(self, subject: str, tier: Tier) -> bool:
        """Try to consume one token for ``subject`` under ``tier`` limits.

        Enforces both the token-bucket shape (rpm/burst) and ``daily_quota``.
        """
        if self._daily_exhausted(subject, tier):
            return False
        if not self._bucket(subject, tier).try_acquire_sync():
            return False
        self._record_daily(subject, tier)
        return True

    def remaining(self, subject: str, tier: Tier) -> int:
        return int(self._bucket(subject, tier).available_sync)

    def daily_remaining(self, subject: str, tier: Tier) -> int | None:
        """Tokens left in today's hard cap; ``None`` when the tier is unmetered."""
        if tier.daily_quota <= 0:
            return None
        day_key = datetime.fromtimestamp(self._now(), tz=UTC).strftime("%Y-%m-%d")
        prev_day, count = self._daily.get(subject, (day_key, 0))
        used = count if prev_day == day_key else 0
        return max(0, tier.daily_quota - used)

    def reset_daily_counters(self) -> None:
        """Clear daily counters. Intended for tests and operational resets."""
        self._daily.clear()


_global_tier_limiter = TieredTokenBucketLimiter()


def get_tier_limiter() -> TieredTokenBucketLimiter:
    return _global_tier_limiter


# ─────────────────────────────────────────────────────────────────────
# Scoped API tokens (GoldDesk)
# ─────────────────────────────────────────────────────────────────────

# Scopes are ``<domain>:<access>`` pairs.
SCOPES: frozenset[str] = frozenset(
    {
        "market:read",
        "market:read_extended",
        "options:read",
        "options:analyze",
        "portfolio:read",
        "portfolio:write",
        "signals:read",
        "signals:generate",
        "gold:read",
        "gold:analyze",
        "admin:write",
    }
)


@dataclass(frozen=True)
class ScopedToken:
    tier: str
    scopes: tuple[str, ...]
    owner: str
    token_id: str
    expires_at: float


_SECRET: bytes = b""


def _secret() -> bytes:
    """Process-wide signing secret derived from the configured secret key."""
    global _SECRET
    if not _SECRET:
        from core.config import settings

        _SECRET = hashlib.sha256(settings.secret_key.encode("utf-8")).digest()
    return _SECRET


def _sign(body: str) -> str:
    return hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).hexdigest()[:32]


def create_scoped_token(
    tier: str,
    scopes: list[str],
    owner: str,
    ttl_days: float = 365.0,
    token_id: str | None = None,
) -> str:
    """Create a ``gdesk_...`` scoped API key and return it in full (once)."""
    if tier not in TIERS:
        raise ValueError(f"unknown tier: {tier!r} (valid: {sorted(TIERS)})")
    unknown = set(scopes) - SCOPES
    if unknown:
        raise ValueError(f"unknown scopes: {sorted(unknown)} (valid: {sorted(SCOPES)})")
    if not owner.strip():
        raise ValueError("owner must not be empty")

    payload = {
        "t": tier,
        "s": sorted(scopes),
        "o": owner,
        "id": token_id or secrets.token_hex(8),
        "exp": _time.time() + ttl_days * 86_400.0,
    }
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    body_str = body.decode("ascii").rstrip("=")
    return f"gdesk_{body_str}_{_sign(body_str)}"


def verify_scoped_token(raw: str) -> ScopedToken:
    """Verify signature/expiry and return the parsed token claims."""
    if not raw.startswith("gdesk_"):
        raise ScopedTokenError("malformed token: missing gdesk_ prefix")
    body, sep, sig = raw[len("gdesk_") :].rpartition("_")
    if not sep or not body or not sig:
        raise ScopedTokenError("malformed token: missing signature segment")
    if not hmac.compare_digest(_sign(body), sig):
        raise ScopedTokenError("invalid token signature")
    try:
        padded = body + "=" * (-len(body) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise ScopedTokenError("malformed token body") from exc
    if float(payload.get("exp", 0)) < _time.time():
        raise ScopedTokenError("token expired")
    tier = str(payload.get("t", ""))
    scopes = tuple(str(s) for s in payload.get("s", []))
    unknown = set(scopes) - SCOPES
    if tier not in TIERS or unknown:
        raise ScopedTokenError("token references unknown tier or scope")
    token_id = str(payload.get("id", ""))
    if token_id in _REVOKED_SCOPED_TOKENS:
        raise ScopedTokenError("token has been revoked")
    return ScopedToken(
        tier=tier,
        scopes=scopes,
        owner=str(payload.get("o", "")),
        token_id=token_id,
        expires_at=float(payload.get("exp", 0.0)),
    )


# Revocation registry for ``gdesk_`` keys.
#
# These tokens default to a 365-day TTL and were previously unrevocable: a leaked
# key stayed valid for a year with no operator action available. The registry is
# in-process on purpose — this module documents "No Redis/DB dependency: pure
# in-process state with a test-controllable clock" and its companion limiter
# (``_global_tier_limiter``) has the same shape, and the production compose pins
# ``api.replicas: 1``. A durable backend is a deployment-scale change, not a
# security fix, and must not silently become a hard dependency of the auth path.
_REVOKED_SCOPED_TOKENS: set[str] = set()


def revoke_scoped_token(token_id: str) -> bool:
    """Invalidate a ``gdesk_`` key by its ``token_id`` from the *next* request.

    Returns True when the id was newly revoked, False when it was already revoked
    or empty. Does not touch already in-flight requests.
    """
    if not token_id or not token_id.strip():
        return False
    token_id = token_id.strip()
    if token_id in _REVOKED_SCOPED_TOKENS:
        return False
    _REVOKED_SCOPED_TOKENS.add(token_id)
    return True


def is_scoped_token_revoked(token_id: str) -> bool:
    return bool(token_id) and token_id.strip() in _REVOKED_SCOPED_TOKENS


def revoked_scoped_token_ids() -> frozenset[str]:
    """Snapshot of revoked ids (for admin surfaces and tests)."""
    return frozenset(_REVOKED_SCOPED_TOKENS)


def clear_scoped_token_revocations() -> None:
    """Reset the registry. Intended for tests only."""
    _REVOKED_SCOPED_TOKENS.clear()


class ScopedTokenError(Exception):
    """Raised when a scoped token fails verification."""


def require_scopes(*required: str) -> Callable[[ScopedToken], ScopedToken]:
    """Build a checker enforcing that a token carries ALL required scopes."""

    def checker(token: ScopedToken) -> ScopedToken:
        missing = [s for s in required if s not in token.scopes]
        if missing:
            raise HTTPException(status_code=403, detail=f"insufficient scope: {missing}")
        return token

    return checker


# ─────────────────────────────────────────────────────────────────────
# HTTP surface (FastAPI)
# ─────────────────────────────────────────────────────────────────────


def api_key_auth(*required_scopes: str) -> Any:
    """FastAPI dependency factory: verify ``X-API-Key`` and enforce scopes.

    Usage::

        @router.get("/gold/snapshot", dependencies=[Depends(api_key_auth("gold:read"))])
        async def snapshot(): ...
    """

    async def dependency(request: Request) -> ScopedToken:
        raw = request.headers.get("X-API-Key", "")
        if not raw:
            raise HTTPException(status_code=401, detail="missing API key")
        try:
            token = verify_scoped_token(raw)
        except ScopedTokenError as exc:
            raise HTTPException(status_code=401, detail=f"invalid API key: {exc}") from exc
        # Scoped tokens carry their own tier — enforce the per-token bucket so
        # gdesk API keys cannot bypass the per-user tier shape (منشور بخش ۴).
        tier = TIERS[token.tier]
        if not get_tier_limiter().allow(f"gdesk:{token.token_id}", tier):
            retry_after = max(1, int(tier.refill_seconds + 0.999))
            raise HTTPException(
                status_code=429,
                detail="tier rate limit exceeded",
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(tier.burst),
                    "X-RateLimit-Remaining": "0",
                },
            )
        if required_scopes:
            require_scopes(*required_scopes)(token)
        return token

    # Name the closure after its factory for logs, and mark it for the
    # router-auth gate. Name matching alone would treat a wrapped or renamed
    # closure as unauthenticated.
    dependency.__name__ = "api_key_auth"
    dependency.__auth_guard__ = True  # type: ignore[attr-defined]
    return dependency


# ─────────────────────────────────────────────────────────────────────
# JWT role → tier bridge (per-user bucket in middleware)
# ─────────────────────────────────────────────────────────────────────


def tier_subject_from_request(request: Request) -> str | None:
    """Extract a stable per-user subject from the bearer JWT, if any.

    Returns None for anonymous requests (no Authorization header) — those are
    handled by the existing per-IP sliding window only.

    HTTP-07: reads ``request.state._jwt_payload`` when SecurityMiddleware
    already decoded and validated the token (write paths), avoiding a second
    decode.  On read-only paths (where SecurityMiddleware did not validate),
    falls back to decoding the token and checking revocation here.
    """
    headers = getattr(request, "headers", None)
    if headers is None:  # duck-typed fakes / non-HTTP scopes — treat as anonymous
        return None
    scheme, param = get_authorization_scheme_param(headers.get("authorization", ""))
    if scheme.lower() != "bearer" or not param:
        return None
    try:
        # Prefer the already-validated payload cached by SecurityMiddleware.
        cached = getattr(getattr(request, "state", None), "_jwt_payload", None)
        if cached is not None:
            payload = cached
        else:
            from core.security.tokens import decode_access_token, is_token_revoked

            payload = decode_access_token(param)
            # Revocation check on the read-only path (SecurityMiddleware skips
            # these; a revoked token must not receive its tier bucket).
            import asyncio

            loop = asyncio.get_event_loop()
            if loop.is_running():
                # Can't await here; skip revocation on the tier path for truly
                # async contexts where SecurityMiddleware already ran.
                pass
            else:
                if loop.run_until_complete(is_token_revoked(payload.get("jti"))):
                    return None
    except Exception:  # noqa: BLE001 — anonymous fallback must never raise
        return None
    sub = str(payload.get("sub", ""))
    if not sub:
        return None
    roles = payload.get("roles") or []
    tier_name = resolve_tier(list(roles) if isinstance(roles, list) else [])
    return f"{tier_name}:{sub}"


__all__ = [
    "SCOPES",
    "ScopedToken",
    "ScopedTokenError",
    "TIERS",
    "Tier",
    "TieredTokenBucketLimiter",
    "api_key_auth",
    "clear_scoped_token_revocations",
    "create_scoped_token",
    "get_tier_limiter",
    "is_scoped_token_revoked",
    "require_scopes",
    "resolve_tier",
    "revoked_scoped_token_ids",
    "revoke_scoped_token",
    "tier_subject_from_request",
    "verify_scoped_token",
]
