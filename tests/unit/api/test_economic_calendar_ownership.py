import json
from datetime import UTC, datetime

from apps.api.endpoints.economic_calendar import (
    _owned_subscription_query,
    _subscription_response,
)
from models.product_platform import EconomicCalendarSubscriptionModel
from product_platform.tenancy.context import TenantContext


def test_subscription_query_is_scoped_to_tenant_and_authenticated_subject() -> None:
    query = _owned_subscription_query(TenantContext("tenant-1", "user-1"))
    sql = str(query)

    assert "economic_calendar_subscriptions.tenant_id" in sql
    assert "economic_calendar_subscriptions.user_id" in sql


def test_subscription_response_decodes_categories_from_persisted_json() -> None:
    row = EconomicCalendarSubscriptionModel(
        id="sub-1",
        tenant_id="tenant-1",
        user_id="user-1",
        name="TSE events",
        channel="email",
        email="owner@example.invalid",
        min_importance=2,
        categories=json.dumps(["central-bank"]),
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        enabled=True,
    )

    response = _subscription_response(row)

    assert response.id == "sub-1"
    assert response.categories == ["central-bank"]
    assert response.email == "owner@example.invalid"
