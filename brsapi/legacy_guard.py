"""Safety primitives for legacy scripts that still call BrsApi directly.

The canonical client owns the persistent and shared budget. Historical raw
transports cannot enforce that budget per wire attempt and fail closed.
"""

from __future__ import annotations

from collections.abc import Callable
from threading import Lock
from typing import Any
from urllib.request import HTTPRedirectHandler, Request, build_opener

import requests

from brsapi.config import BrsApiSettings
from brsapi.rate_limiter import DEFAULT_GLOBAL_DAILY_LIMIT


class LegacyProviderDisabled(RuntimeError):
    """Raised when a legacy direct downloader is used in DB-only mode."""


class LegacyRequestBudgetExhausted(RuntimeError):
    """Raised before a legacy direct request would exceed the safe ceiling."""


def require_governed_transport() -> None:
    """Block old raw live transports even if the app is otherwise enabled."""
    raise LegacyProviderDisabled(
        "Unmetered BrsApi transport disabled; use the shared BrsApiClient or the bounded shared-ledger task"
    )


def require_live_enabled() -> BrsApiSettings:
    """Require an explicit live switch and a configured key before network I/O."""

    config = BrsApiSettings()
    if not config.enabled:
        raise LegacyProviderDisabled(
            "BRSAPI_ENABLED=true is required for a legacy direct BrsApi request"
        )
    if not config.api_key.strip():
        raise LegacyProviderDisabled("BRSAPI_API_KEY is required for a live BrsApi request")
    require_governed_transport()
    return config


class LegacyRequestBudget:
    """Thread-safe per-process budget for a legacy direct downloader.

    This is intentionally a hard *run* ceiling.  Cross-process/day accounting
    remains the responsibility of the canonical client's persistent governor;
    legacy scripts are therefore not allowed to request a larger limit.
    """

    def __init__(self, limit: int = DEFAULT_GLOBAL_DAILY_LIMIT) -> None:
        if limit < 1 or limit > DEFAULT_GLOBAL_DAILY_LIMIT:
            raise ValueError(
                f"legacy request limit must be between 1 and {DEFAULT_GLOBAL_DAILY_LIMIT}"
            )
        self.limit = limit
        self.used = 0
        self._lock = Lock()

    def reserve(self) -> None:
        with self._lock:
            if self.used >= self.limit:
                raise LegacyRequestBudgetExhausted(
                    f"legacy request budget exhausted at {self.limit} requests"
                )
            self.used += 1


_DEFAULT_BUDGET = LegacyRequestBudget()


def guarded_get(
    url: str,
    *,
    budget: LegacyRequestBudget | None = None,
    **kwargs: Any,
) -> requests.Response:
    """Perform a guarded synchronous GET for a legacy BrsApi call."""

    require_live_enabled()
    (budget or _DEFAULT_BUDGET).reserve()
    return requests.get(url, **kwargs)


def guarded_call(
    request_callable: Callable[..., Any],
    *args: Any,
    budget: LegacyRequestBudget | None = None,
    **kwargs: Any,
) -> Any:
    """Guard a legacy session/request callable without exposing its transport."""

    require_live_enabled()
    (budget or _DEFAULT_BUDGET).reserve()
    return request_callable(*args, **kwargs)


class _RejectProviderRedirect(HTTPRedirectHandler):
    """Expose the provider's redirect response without another outbound request."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def guarded_urlopen(
    request: Request,
    *,
    timeout: float,
    budget: LegacyRequestBudget | None = None,
) -> Any:
    """Perform a guarded synchronous ``urllib`` GET for a legacy call."""

    require_live_enabled()
    (budget or _DEFAULT_BUDGET).reserve()
    return build_opener(_RejectProviderRedirect()).open(request, timeout=timeout)

