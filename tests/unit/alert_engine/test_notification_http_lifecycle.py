"""Verify persisted alert acknowledgements through the actual HTTP routes."""

from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.api.endpoints import alert_monitors
from models.alert_engine import AlertNotificationModel


@pytest.mark.asyncio
async def test_notification_ack_does_not_cross_owner_or_tenant():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(AlertNotificationModel.__table__.create)
        async with sessions.begin() as session:
            for identifier, user, tenant in (("a", "owner", "one"), ("b", "owner", "two"), ("c", "other", "one")):
                session.add(AlertNotificationModel(
                    id=identifier, user_id=user, tenant_id=tenant, severity="info",
                    event_type="test", title=identifier, dedupe_key="trigger",
                    created_at=datetime(2026, 12, 9, tzinfo=UTC),
                ))

        async def db():
            async with sessions.begin() as session:
                yield session

        async def owner():
            return {"sub": "owner"}

        async def context(request: Request):
            return SimpleNamespace(tenant_id=request.headers["x-test-tenant"])

        app = FastAPI()
        app.include_router(alert_monitors.router, prefix="/alerts")
        app.dependency_overrides.update({
            alert_monitors.get_db_session: db,
            alert_monitors.get_current_user: owner,
            alert_monitors.get_tenant_context: context,
        })
        path = "/alerts/engine/notifications"
        one = {"x-test-tenant": "one"}
        two = {"x-test-tenant": "two"}

        def data(response):
            assert response.status_code == 200
            payload = response.json()
            assert payload["success"] is True
            return payload["data"]

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://alerts.test") as client:
            before = data(await client.get(path, headers=one))
            assert before["unacknowledged_count"] == 1
            assert [item["id"] for item in before["items"]] == ["a"]
            assert before["items"][0]["in_platform_state"] == "stored"
            assert before["items"][0]["acknowledged_at"] is None

            for identifier in ("b", "c", "a"):
                ack = await client.post(f"{path}/ack", headers=one, json={"notification_id": identifier})
                assert data(ack) == {"acknowledged": int(identifier == "a")}

            after = data(await client.get(path, headers=one))
            assert after["unacknowledged_count"] == 0
            assert [item["id"] for item in after["items"]] == ["a"]
            assert after["items"][0]["acknowledged_at"] is not None

            unread = await client.get(path, headers=one, params={"unacknowledged_only": "true"})
            assert data(unread) == {"items": [], "unacknowledged_count": 0}

            untouched = data(await client.get(path, headers=two))
            assert untouched["unacknowledged_count"] == 1
            assert [item["id"] for item in untouched["items"]] == ["b"]
            assert untouched["items"][0]["acknowledged_at"] is None
    finally:
        await engine.dispose()
