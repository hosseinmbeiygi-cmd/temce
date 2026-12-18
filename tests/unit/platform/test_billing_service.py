from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from product_platform.billing.service import (
    BillingEvent,
    BillingEventProcessor,
    BillingEventType,
    BillingValidationError,
    SubscriptionProjection,
)


def _event(event_type: BillingEventType) -> BillingEvent:
    return BillingEvent(
        provider="gateway-x",
        provider_event_id="evt-1",
        event_type=event_type,
        tenant_id="tenant-1",
        provider_subscription_id="sub-ext-1",
        plan_id="pro",
        period_start=datetime(2026, 12, 1, tzinfo=UTC),
        period_end=datetime(2027, 1, 1, tzinfo=UTC),
        payload={"amount": 100},
        signature_verified=True,
    )


def test_activation_projects_active_subscription() -> None:
    projection = BillingEventProcessor().project(_event(BillingEventType.ACTIVATED))

    assert projection == SubscriptionProjection(
        tenant_id="tenant-1",
        provider="gateway-x",
        provider_subscription_id="sub-ext-1",
        status="active",
        plan_id="pro",
        period_start=datetime(2026, 12, 1, tzinfo=UTC),
        period_end=datetime(2027, 1, 1, tzinfo=UTC),
    )


@pytest.mark.parametrize(
    ("event_type", "status"),
    [
        (BillingEventType.RENEWED, "active"),
        (BillingEventType.PAST_DUE, "past_due"),
        (BillingEventType.CANCELLED, "cancelled"),
    ],
)
def test_event_type_maps_to_subscription_status(event_type: BillingEventType, status: str) -> None:
    assert BillingEventProcessor().project(_event(event_type)).status == status


def test_event_key_is_stable_for_webhook_idempotency() -> None:
    event = _event(BillingEventType.ACTIVATED)
    assert event.event_key == "gateway-x:evt-1"
    assert BillingEventProcessor().already_processed({event.event_key}, event)


def test_invalid_event_cannot_project_without_tenant_or_external_id() -> None:
    event = _event(BillingEventType.ACTIVATED)
    invalid = replace(event, tenant_id="", provider_subscription_id="")

    with pytest.raises(BillingValidationError):
        BillingEventProcessor().project(invalid)


def test_unverified_provider_event_cannot_activate_entitlement() -> None:
    event = replace(_event(BillingEventType.ACTIVATED), signature_verified=False)

    with pytest.raises(BillingValidationError, match="verified"):
        BillingEventProcessor().project(event)
