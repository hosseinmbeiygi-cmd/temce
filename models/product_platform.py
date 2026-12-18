from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base, TimestampMixin


class TenantModel(TimestampMixin, Base):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default=sa.text("'active'"), index=True)


class TenantMembershipModel(TimestampMixin, Base):
    __tablename__ = "tenant_memberships"
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", name="uq_tenant_memberships_tenant_user"),)

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(30), nullable=False, server_default=sa.text("'member'"))
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default=sa.text("'active'"), index=True)


class PlanModel(TimestampMixin, Base):
    __tablename__ = "plans"

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    is_public: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.text("true"))
    is_active: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.text("true"), index=True)


class PlanEntitlementModel(TimestampMixin, Base):
    __tablename__ = "plan_entitlements"
    __table_args__ = (UniqueConstraint("plan_id", "capability", name="uq_plan_entitlements_plan_capability"),)

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    plan_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("plans.id", ondelete="CASCADE"), nullable=False, index=True
    )
    capability: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    quota_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)


class SubscriptionModel(TimestampMixin, Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("provider", "provider_subscription_id", name="uq_subscriptions_provider_external_id"),
    )

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(40), nullable=False, server_default=sa.text("'internal'"))
    provider_subscription_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False, server_default=sa.text("'active'"), index=True)
    current_period_start: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SubscriptionItemModel(TimestampMixin, Base):
    __tablename__ = "subscription_items"
    __table_args__ = (UniqueConstraint("subscription_id", "add_on_key", name="uq_subscription_items_subscription_addon"),)

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    subscription_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("subscriptions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    plan_id: Mapped[str | None] = mapped_column(
        String(50), ForeignKey("plans.id", ondelete="SET NULL"), nullable=True, index=True
    )
    add_on_key: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default=sa.text("'active'"), index=True)


class EntitlementGrantModel(TimestampMixin, Base):
    __tablename__ = "entitlement_grants"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "capability", "source", "starts_at", name="uq_entitlement_grants_tenant_capability_source"
        ),
    )

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[str | None] = mapped_column(
        String(50), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    subscription_id: Mapped[str | None] = mapped_column(
        String(50), ForeignKey("subscriptions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    capability: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    effect: Mapped[str] = mapped_column(String(10), nullable=False, server_default=sa.text("'allow'"))
    source: Mapped[str] = mapped_column(String(160), nullable=False)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    quota_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)


class EntitlementOperationModel(TimestampMixin, Base):
    """Durable idempotency record for entitlement mutations.

    The unique operation key closes the race between two API requests carrying
    the same idempotency key.  ``request_hash`` makes reuse of that key with a
    different payload an explicit conflict instead of a second grant.
    """

    __tablename__ = "entitlement_operations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "operator_id", "idempotency_key", name="uq_entitlement_operations_tenant_operator_key"
        ),
    )

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    operator_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    target_user_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    grant_ids: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default=sa.text("'pending'"), index=True)


class UsageCounterModel(TimestampMixin, Base):
    __tablename__ = "usage_counters"
    __table_args__ = (UniqueConstraint("tenant_id", "capability", "period", name="uq_usage_counters_tenant_capability_period"),)

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    capability: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    period: Mapped[str] = mapped_column(String(40), nullable=False)
    consumed: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa.text("0"))


class ApiKeyModel(TimestampMixin, Base):
    __tablename__ = "api_keys"
    __table_args__ = (UniqueConstraint("token_hash", name="uq_api_keys_token_hash"),)

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_by: Mapped[str | None] = mapped_column(
        String(50), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    scopes: Mapped[str] = mapped_column(Text, nullable=False, server_default=sa.text("'[]'"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class BillingEventModel(TimestampMixin, Base):
    __tablename__ = "billing_events"
    __table_args__ = (UniqueConstraint("provider", "provider_event_id", name="uq_billing_events_provider_event"),)

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    tenant_id: Mapped[str | None] = mapped_column(
        String(50), ForeignKey("tenants.id", ondelete="SET NULL"), nullable=True, index=True
    )
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    provider_event_id: Mapped[str] = mapped_column(String(160), nullable=False)
    event_type: Mapped[str] = mapped_column(String(120), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class EconomicCalendarSubscriptionModel(TimestampMixin, Base):
    """Tenant-owned notification subscription for economic-calendar events."""

    __tablename__ = "economic_calendar_subscriptions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "id", name="uq_economic_calendar_subscriptions_owner_id"),
    )

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    telegram_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    min_importance: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sa.text("3"))
    categories: Mapped[str] = mapped_column(Text, nullable=False, server_default=sa.text("'[]'"))
    enabled: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.text("true"), index=True)


__all__ = [
    "ApiKeyModel",
    "BillingEventModel",
    "EntitlementGrantModel",
    "EntitlementOperationModel",
    "EconomicCalendarSubscriptionModel",
    "PlanEntitlementModel",
    "PlanModel",
    "SubscriptionItemModel",
    "SubscriptionModel",
    "TenantMembershipModel",
    "TenantModel",
    "UsageCounterModel",
]
