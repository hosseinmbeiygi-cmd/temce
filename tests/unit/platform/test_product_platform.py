from datetime import UTC, datetime, timedelta

import pytest

from product_platform.entitlements.catalog import Capability, EntitlementGrant, EntitlementSnapshot
from product_platform.entitlements.service import EntitlementService
from product_platform.tenancy.context import TenantContext
from product_platform.usage.store import InMemoryUsageStore, UsageLimitExceeded

NOW = datetime(2026, 1, 10, 10, tzinfo=UTC)


def test_free_tenant_can_use_basic_market_data_but_not_realtime_data() -> None:
    snapshot = EntitlementSnapshot.for_plan("free", tenant_id="tenant-1")
    service = EntitlementService()

    assert service.check(TenantContext("tenant-1", "user-1"), snapshot, Capability.MARKET_READ_BASIC, NOW).allowed
    assert not service.check(
        TenantContext("tenant-1", "user-1"), snapshot, Capability.MARKET_READ_REALTIME, NOW
    ).allowed


def test_active_paid_grant_enables_one_module_without_changing_free_plan() -> None:
    snapshot = EntitlementSnapshot.for_plan("free", tenant_id="tenant-1").with_grant(
        EntitlementGrant.allow(Capability.BACKTEST_PRO, source="addon:backtest", starts_at=NOW - timedelta(days=1))
    )
    decision = EntitlementService().check(
        TenantContext("tenant-1", "user-1"), snapshot, Capability.BACKTEST_PRO, NOW
    )

    assert decision.allowed
    assert decision.reason == "grant:addon:backtest"


def test_expired_grant_and_explicit_deny_are_not_usable() -> None:
    snapshot = EntitlementSnapshot.for_plan("pro", tenant_id="tenant-1").with_grant(
        EntitlementGrant.allow(
            Capability.ML_TRAIN,
            source="addon:ml",
            starts_at=NOW - timedelta(days=2),
            ends_at=NOW - timedelta(days=1),
        )
    ).with_grant(
        EntitlementGrant.deny(
            Capability.MARKET_READ_REALTIME,
            source="compliance:hold",
            starts_at=NOW - timedelta(hours=1),
        )
    )
    service = EntitlementService()
    context = TenantContext("tenant-1", "user-1")

    assert not service.check(context, snapshot, Capability.ML_TRAIN, NOW).allowed
    denied = service.check(context, snapshot, Capability.MARKET_READ_REALTIME, NOW)
    assert not denied.allowed
    assert denied.reason == "deny:compliance:hold"


def test_context_cannot_authorize_a_different_tenant() -> None:
    snapshot = EntitlementSnapshot.for_plan("free", tenant_id="tenant-1")

    with pytest.raises(ValueError, match="tenant context does not match"):
        EntitlementService().check(
            TenantContext("tenant-2", "user-1"), snapshot, Capability.MARKET_READ_BASIC, NOW
        )


def test_usage_store_is_hard_limited_and_idempotent() -> None:
    store = InMemoryUsageStore()
    limit = store.limit("tenant-1", Capability.BACKTEST_BASIC, period="2026-01-10", maximum=2)

    assert store.consume(limit, amount=1, operation_id="run-1").consumed == 1
    assert store.consume(limit, amount=1, operation_id="run-1").consumed == 1
    assert store.consume(limit, amount=1, operation_id="run-2").consumed == 2

    with pytest.raises(UsageLimitExceeded):
        store.consume(limit, amount=1, operation_id="run-3")
