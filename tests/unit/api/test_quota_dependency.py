from __future__ import annotations

import pytest
from starlette.requests import Request

from apps.api.dependencies import consume_quota, get_entitlement_snapshot, require_capability
from product_platform.entitlements.catalog import Capability, EntitlementGrant, EntitlementSnapshot
from product_platform.tenancy.context import TenantContext


class FakeRedis:
    async def eval(self, *_args: object) -> list[int]:
        return [1, 9, 0]


class FakeCache:
    client = FakeRedis()


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/test",
            "headers": [(b"idempotency-key", b"operation-1")],
        }
    )


@pytest.mark.asyncio
async def test_consume_quota_uses_snapshot_limit_and_idempotency(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.config import settings

    # Keep this metering-path test independent from the developer's local
    # PRIVATE_MODE setting.  Private-mode pass-through is covered explicitly
    # by the following test.
    monkeypatch.setattr(settings, "private_mode", False, raising=False)
    monkeypatch.setattr("apps.api.dependencies.get_cache", lambda: FakeCache())
    result = await consume_quota(
        Capability.SIGNALS_BASIC,
        request=_request(),
        context=TenantContext("tenant-1", "user-1"),
        snapshot=EntitlementSnapshot(
            "tenant-1", ("free",), quota_limits=((Capability.SIGNALS_BASIC, 10),)
        ),
    )

    assert result.consumed == 1
    assert result.remaining == 9


@pytest.mark.asyncio
async def test_private_mode_does_not_require_usage_store(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.config import settings

    monkeypatch.setattr(settings, "private_mode", True, raising=False)
    monkeypatch.setattr("apps.api.dependencies.get_cache", lambda: None)
    result = await consume_quota(
        Capability.SIGNALS_BASIC,
        request=_request(),
        context=TenantContext("tenant-1", "user-1"),
        snapshot=EntitlementSnapshot(
            "tenant-1", ("free",), quota_limits=((Capability.SIGNALS_BASIC, 1),)
        ),
    )

    assert result is None


@pytest.mark.asyncio
async def test_zero_quota_is_not_treated_as_unlimited(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from product_platform.usage.store import UsageLimitExceeded

    class CacheWithClient:
        client = object()

    async def reject(*_args: object, **_kwargs: object) -> None:
        raise UsageLimitExceeded("zero quota")

    monkeypatch.setattr("apps.api.dependencies.get_cache", lambda: CacheWithClient())
    monkeypatch.setattr("product_platform.usage.redis_store.RedisUsageStore.consume", reject)
    from core.config import settings

    monkeypatch.setattr(settings, "private_mode", False, raising=False)
    with pytest.raises(HTTPException) as excinfo:
        await consume_quota(
            Capability.SIGNALS_BASIC,
            request=_request(),
            context=TenantContext("tenant-1", "user-1"),
            snapshot=EntitlementSnapshot(
                "tenant-1", ("free",), quota_limits=((Capability.SIGNALS_BASIC, 0),)
            ),
        )
    assert excinfo.value.status_code == 429


@pytest.mark.asyncio
async def test_missing_redis_returns_service_unavailable_instead_of_attribute_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import HTTPException

    from core.config import settings

    monkeypatch.setattr(settings, "private_mode", False, raising=False)
    monkeypatch.setattr("apps.api.dependencies.get_cache", lambda: None)

    with pytest.raises(HTTPException) as excinfo:
        await consume_quota(
            Capability.SIGNALS_BASIC,
            request=_request(),
            context=TenantContext("tenant-1", "user-1"),
            snapshot=EntitlementSnapshot(
                "tenant-1", ("free",), quota_limits=((Capability.SIGNALS_BASIC, 1),)
            ),
        )

    assert excinfo.value.status_code == 503


@pytest.mark.asyncio
async def test_private_mode_allows_capability_without_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.config import settings

    monkeypatch.setattr(settings, "private_mode", True, raising=False)
    decision = await require_capability(Capability.ML_TRAIN)(
        context=TenantContext("tenant-1", "user-1"),
        snapshot=EntitlementSnapshot("tenant-1", ()),
    )

    assert decision.allowed is True
    assert decision.reason == "mode:private"


@pytest.mark.asyncio
async def test_private_mode_does_not_query_commercial_entitlements(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.config import settings

    class EmptyResult:
        def scalars(self):
            return self

        def all(self):
            return []

    class DenyOnlySession:
        async def execute(self, _statement):
            assert "entitlement_grants" in str(_statement)
            assert "FROM subscriptions" not in str(_statement)
            return EmptyResult()

    monkeypatch.setattr(settings, "private_mode", True, raising=False)
    snapshot = await get_entitlement_snapshot(
        context=TenantContext("tenant-1", "user-1"),
        session=DenyOnlySession(),
    )

    assert snapshot.tenant_id == "tenant-1"
    assert snapshot.plan_ids == ()
    assert snapshot.grants == ()


@pytest.mark.asyncio
async def test_private_mode_still_honors_explicit_compliance_deny(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from core.config import settings

    monkeypatch.setattr(settings, "private_mode", True, raising=False)
    snapshot = EntitlementSnapshot(
        "tenant-1",
        (),
        grants=(EntitlementGrant.deny(Capability.ML_TRAIN, source="compliance:halt"),),
    )

    with pytest.raises(HTTPException) as excinfo:
        await require_capability(Capability.ML_TRAIN)(
            context=TenantContext("tenant-1", "user-1"),
            snapshot=snapshot,
        )

    assert excinfo.value.status_code == 403
