from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from product_platform.entitlements.catalog import Capability, EntitlementGrant


@dataclass(frozen=True, slots=True)
class FreeAccessGrantRequest:
    capability: Capability
    source: str
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    quota_limit: int | None = None


def build_free_access_grant(request: FreeAccessGrantRequest) -> EntitlementGrant:
    source = request.source.strip()
    if not source:
        raise ValueError("source must not be empty")
    if request.ends_at is not None and request.starts_at is not None and request.ends_at <= request.starts_at:
        raise ValueError("ends_at must be after starts_at")
    if request.quota_limit is not None and request.quota_limit < 0:
        raise ValueError("quota_limit must be non-negative or None")
    return EntitlementGrant.allow(
        request.capability,
        source=f"free-access:{source}",
        starts_at=request.starts_at,
        ends_at=request.ends_at,
        quota_limit=request.quota_limit,
    )
