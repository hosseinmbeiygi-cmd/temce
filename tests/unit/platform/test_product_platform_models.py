from sqlalchemy import inspect

from models.base import Base
from models.product_platform import (
    ApiKeyModel,
    BillingEventModel,
    EconomicCalendarSubscriptionModel,
    EntitlementGrantModel,
    EntitlementOperationModel,
    PlanEntitlementModel,
    SubscriptionItemModel,
    SubscriptionModel,
    TenantMembershipModel,
    UsageCounterModel,
)


def test_product_platform_tables_are_registered_with_tenant_scoping() -> None:
    expected = {
        "tenants",
        "tenant_memberships",
        "plans",
        "plan_entitlements",
        "subscriptions",
        "subscription_items",
        "entitlement_grants",
        "entitlement_operations",
        "usage_counters",
        "api_keys",
        "billing_events",
        "economic_calendar_subscriptions",
    }

    assert expected.issubset(Base.metadata.tables)
    for table_name in expected:
        table = Base.metadata.tables[table_name]
        assert "id" in table.c

    assert "tenant_id" in inspect(TenantMembershipModel).columns
    assert "tenant_id" in inspect(SubscriptionModel).columns
    assert "tenant_id" in inspect(EntitlementGrantModel).columns
    assert "tenant_id" in inspect(UsageCounterModel).columns
    assert "tenant_id" in inspect(ApiKeyModel).columns
    assert "tenant_id" in inspect(BillingEventModel).columns
    assert "tenant_id" in inspect(EconomicCalendarSubscriptionModel).columns
    assert "user_id" in inspect(EconomicCalendarSubscriptionModel).columns
    assert "request_hash" in inspect(EntitlementOperationModel).columns
    assert "grant_ids" in inspect(EntitlementOperationModel).columns


def test_product_platform_models_keep_subscription_and_plan_links() -> None:
    assert any(fk.target_fullname == "tenants.id" for fk in TenantMembershipModel.__table__.c.tenant_id.foreign_keys)
    assert any(fk.target_fullname == "plans.id" for fk in PlanEntitlementModel.__table__.c.plan_id.foreign_keys)
    assert any(
        fk.target_fullname == "subscriptions.id" for fk in SubscriptionItemModel.__table__.c.subscription_id.foreign_keys
    )
    assert any(fk.target_fullname == "subscriptions.id" for fk in EntitlementGrantModel.__table__.c.subscription_id.foreign_keys)


def test_billing_event_provider_id_is_unique_for_webhook_idempotency() -> None:
    constraint_names = {constraint.name for constraint in BillingEventModel.__table__.constraints}
    assert "uq_billing_events_provider_event" in constraint_names


def test_billing_events_keep_a_tenant_foreign_key_for_webhook_scope() -> None:
    assert any(
        fk.target_fullname == "tenants.id" for fk in BillingEventModel.__table__.c.tenant_id.foreign_keys
    )


def test_free_access_operation_key_is_unique_per_tenant_and_operator() -> None:
    constraint_names = {constraint.name for constraint in EntitlementOperationModel.__table__.constraints}
    assert "uq_entitlement_operations_tenant_operator_key" in constraint_names
