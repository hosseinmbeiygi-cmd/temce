from datetime import UTC, datetime

from product_platform.entitlements.catalog import Capability, GrantEffect
from product_platform.entitlements.persistence import snapshot_from_records
from product_platform.entitlements.service import EntitlementService
from product_platform.tenancy.context import TenantContext


def test_snapshot_from_persistence_rows_preserves_plans_and_grants() -> None:
    snapshot = snapshot_from_records(
        "tenant-1",
        ["free", "pro"],
        [
            {
                "capability": "ml.train",
                "effect": "allow",
                "source": "addon:ml",
                "starts_at": datetime(2026, 1, 1, tzinfo=UTC),
                "ends_at": None,
            }
        ],
    )

    assert snapshot.tenant_id == "tenant-1"
    assert snapshot.plan_ids == ("free", "pro")
    assert snapshot.grants[0].capability is Capability.ML_TRAIN
    assert snapshot.grants[0].effect is GrantEffect.ALLOW


def test_naive_database_dates_are_safe_against_aware_decision_clock() -> None:
    snapshot = snapshot_from_records(
        "tenant-1",
        ["free"],
        [
            {
                "capability": "ml.train",
                "effect": "allow",
                "source": "addon:ml",
                "starts_at": datetime(2026, 1, 1),
                "ends_at": datetime(2026, 2, 1),
            }
        ],
    )

    decision = EntitlementService().check(
        TenantContext("tenant-1", "user-1"),
        snapshot,
        Capability.ML_TRAIN,
        datetime(2026, 1, 10, tzinfo=UTC),
    )

    assert decision.allowed


def test_snapshot_preserves_plan_quota_limits() -> None:
    snapshot = snapshot_from_records(
        "tenant-1",
        ["free"],
        [],
        [
            {"capability": "signals.basic", "quota_limit": 1000},
            {"capability": "alerts.basic", "quota_limit": 10},
        ],
    )

    assert snapshot.quota_for(Capability.SIGNALS_BASIC) == 1000
    assert snapshot.quota_for(Capability.ALERTS_BASIC) == 10


def test_explicit_grant_can_carry_a_free_access_quota() -> None:
    snapshot = snapshot_from_records(
        "tenant-1",
        ["free"],
        [
            {
                "capability": "signals.pro",
                "effect": "allow",
                "source": "free-access:campaign-1",
                "quota_limit": 50,
            }
        ],
    )

    assert snapshot.quota_for(Capability.SIGNALS_PRO) == 50
