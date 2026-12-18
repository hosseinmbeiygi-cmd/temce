from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from product_platform.entitlements.catalog import Capability, GrantEffect
from product_platform.entitlements.grants import FreeAccessGrantRequest, build_free_access_grant


def test_free_access_grant_is_an_expiring_allow_without_billing() -> None:
    now = datetime(2026, 12, 2, tzinfo=UTC)
    grant = build_free_access_grant(
        FreeAccessGrantRequest(
            capability=Capability.SIGNALS_PRO,
            source="campaign-1",
            starts_at=now,
            ends_at=now + timedelta(days=7),
            quota_limit=50,
        )
    )

    assert grant.effect is GrantEffect.ALLOW
    assert grant.source == "free-access:campaign-1"
    assert grant.quota_limit == 50
    assert grant.active_at(now)


def test_free_access_grant_rejects_invalid_window() -> None:
    now = datetime(2026, 12, 2, tzinfo=UTC)

    with pytest.raises(ValueError, match="ends_at"):
        build_free_access_grant(
            FreeAccessGrantRequest(
                capability=Capability.SIGNALS_PRO,
                source="campaign-1",
                starts_at=now,
                ends_at=now,
            )
        )
