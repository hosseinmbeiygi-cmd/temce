from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any


class BillingEventType(StrEnum):
    ACTIVATED = "subscription.activated"
    RENEWED = "subscription.renewed"
    PAST_DUE = "subscription.past_due"
    CANCELLED = "subscription.cancelled"


class BillingValidationError(ValueError):
    """A provider adapter supplied an incomplete or unsafe billing event."""


@dataclass(frozen=True, slots=True)
class BillingEvent:
    provider: str
    provider_event_id: str
    event_type: BillingEventType
    tenant_id: str
    provider_subscription_id: str
    plan_id: str | None
    period_start: datetime | None
    period_end: datetime | None
    payload: dict[str, Any]
    # Provider adapters must verify the webhook signature and normalize the
    # event before handing it to this provider-neutral projection layer.
    signature_verified: bool = False

    @property
    def event_key(self) -> str:
        return f"{self.provider.strip()}:{self.provider_event_id.strip()}"


@dataclass(frozen=True, slots=True)
class SubscriptionProjection:
    tenant_id: str
    provider: str
    provider_subscription_id: str
    status: str
    plan_id: str | None
    period_start: datetime | None
    period_end: datetime | None


class BillingEventProcessor:
    """Provider-neutral billing event validation and subscription projection."""

    _STATUS_BY_EVENT = {
        BillingEventType.ACTIVATED: "active",
        BillingEventType.RENEWED: "active",
        BillingEventType.PAST_DUE: "past_due",
        BillingEventType.CANCELLED: "cancelled",
    }

    def project(self, event: BillingEvent) -> SubscriptionProjection:
        if not event.signature_verified:
            raise BillingValidationError("provider event signature must be verified before projection")
        if not event.provider.strip():
            raise BillingValidationError("provider is required")
        if not event.provider_event_id.strip():
            raise BillingValidationError("provider_event_id is required")
        if not event.tenant_id.strip():
            raise BillingValidationError("tenant_id is required")
        if not event.provider_subscription_id.strip():
            raise BillingValidationError("provider_subscription_id is required")
        if event.period_end is not None and event.period_start is not None and event.period_end <= event.period_start:
            raise BillingValidationError("period_end must be after period_start")
        return SubscriptionProjection(
            tenant_id=event.tenant_id,
            provider=event.provider,
            provider_subscription_id=event.provider_subscription_id,
            status=self._STATUS_BY_EVENT[event.event_type],
            plan_id=event.plan_id,
            period_start=event.period_start,
            period_end=event.period_end,
        )

    @staticmethod
    def already_processed(processed_keys: set[str], event: BillingEvent) -> bool:
        return event.event_key in processed_keys
