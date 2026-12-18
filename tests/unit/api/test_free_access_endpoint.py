from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from apps.api.endpoints.entitlements import (
    FreeAccessGrantRequest,
    build_grant_rows,
    grant_free_access,
)
from models.product_platform import EntitlementGrantModel, EntitlementOperationModel
from product_platform.entitlements.catalog import Capability
from product_platform.tenancy.context import TenantContext


def test_free_access_rows_are_tenant_scoped_and_not_subscription_backed() -> None:
    rows = build_grant_rows(
        FreeAccessGrantRequest(
            tenant_id="tenant-1",
            user_id="user-1",
            capabilities=[Capability.SIGNALS_PRO, Capability.ALERTS_CUSTOM],
            source="pilot-2026",
            starts_at=datetime(2026, 12, 2, tzinfo=UTC),
            ends_at=datetime(2027, 1, 2, tzinfo=UTC),
            quota_limit=25,
        ),
        tenant_id="tenant-1",
        operator_id="admin-1",
        idempotency_key="grant-1",
    )

    assert len(rows) == 2
    assert {row.tenant_id for row in rows} == {"tenant-1"}
    assert {row.subscription_id for row in rows} == {None}
    assert {row.user_id for row in rows} == {"user-1"}
    assert {row.quota_limit for row in rows} == {25}
    assert all(row.source.startswith("free-access:admin-1:grant-1:") for row in rows)


def test_free_access_source_stays_within_database_limit_for_long_reason() -> None:
    rows = build_grant_rows(
        FreeAccessGrantRequest(
            tenant_id="tenant-1",
            user_id="user-1",
            capabilities=[Capability.SIGNALS_PRO],
            source="reason-" + ("x" * 113),
        ),
        tenant_id="tenant-1",
        operator_id="admin-1",
        idempotency_key="grant-1",
    )

    assert len(rows[0].source) <= 160
    assert rows[0].source.startswith("free-access:admin-1:grant-1:signals.pro:")


@pytest.mark.asyncio
async def test_free_access_rejects_an_oversized_idempotency_key() -> None:
    class _Result:
        def scalar_one_or_none(self):
            return SimpleNamespace(status="active")

    class _Session:
        async def execute(self, _statement):
            return _Result()

    with pytest.raises(HTTPException) as exc_info:
        await grant_free_access(
            FreeAccessGrantRequest(
                tenant_id="tenant-1",
                user_id="user-1",
                capabilities=[Capability.SIGNALS_PRO],
                source="pilot-2026",
            ),
            idempotency_key="k" * 65,
            current_user={"sub": "admin-1"},
            context=TenantContext("tenant-1", "admin-1", frozenset({"admin"})),
            session=_Session(),
        )

    assert exc_info.value.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("idempotency_key", [None, "  "])
async def test_free_access_requires_an_explicit_idempotency_key(idempotency_key: str | None) -> None:
    class _Session:
        async def execute(self, _statement):
            raise AssertionError("idempotency validation must happen before database access")

    with pytest.raises(HTTPException) as exc_info:
        await grant_free_access(
            FreeAccessGrantRequest(
                tenant_id="tenant-1",
                user_id="user-1",
                capabilities=[Capability.SIGNALS_PRO],
                source="pilot-2026",
            ),
            idempotency_key=idempotency_key,
            current_user={"sub": "admin-1"},
            context=TenantContext("tenant-1", "admin-1", frozenset({"admin"})),
            session=_Session(),
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Idempotency-Key is required"


@pytest.mark.asyncio
async def test_free_access_replay_with_same_idempotency_key_does_not_duplicate_grants() -> None:
    class _Result:
        def __init__(self, *, membership=None, grants=None, operation=None) -> None:
            self._membership = membership
            self._grants = list(grants or [])
            self._operation = operation

        def scalar_one_or_none(self):
            return self._operation if self._operation is not None else self._membership

        def scalars(self):
            return SimpleNamespace(all=lambda: list(self._grants))

    class _Session:
        def __init__(self) -> None:
            self.added: list[object] = []
            self.grants: list[EntitlementGrantModel] = []
            self.operation: EntitlementOperationModel | None = None
            self.grant_queries = 0

        async def execute(self, statement):
            sql = str(statement)
            if "tenant_memberships" in sql:
                return _Result(membership=SimpleNamespace(status="active"))
            if "entitlement_operations" in sql:
                return _Result(operation=self.operation)
            self.grant_queries += 1
            return _Result(grants=self.grants)

        def add(self, value) -> None:
            self.added.append(value)
            if isinstance(value, EntitlementGrantModel):
                self.grants.append(value)
            elif isinstance(value, EntitlementOperationModel):
                self.operation = value

        async def flush(self) -> None:
            return None

    request = FreeAccessGrantRequest(
        tenant_id="tenant-1",
        user_id="user-1",
        capabilities=[Capability.SIGNALS_PRO, Capability.ALERTS_CUSTOM],
        source="pilot-2026",
    )
    session = _Session()
    context = TenantContext("tenant-1", "admin-1", frozenset({"admin"}))

    first = await grant_free_access(
        request,
        idempotency_key="grant-1",
        current_user={"sub": "admin-1"},
        context=context,
        session=session,
    )
    second = await grant_free_access(
        request,
        idempotency_key="grant-1",
        current_user={"sub": "admin-1"},
        context=context,
        session=session,
    )

    assert second["idempotent_replay"] is True
    assert second["grant_ids"] == first["grant_ids"]
    assert len(session.grants) == 2
    audit_rows = [row for row in session.added if row.__class__.__name__ == "AuditLogModel"]
    assert len(audit_rows) == 2
    assert {row.tenant_id for row in audit_rows} == {"tenant-1"}
    assert session.grant_queries == 2
    assert session.operation is not None
    assert session.operation.status == "completed"
    assert json.loads(session.operation.grant_ids or "[]") == first["grant_ids"]


@pytest.mark.asyncio
async def test_free_access_replays_the_winner_after_operation_key_race() -> None:
    class _Result:
        def __init__(self, *, membership=None, grants=None, operation=None) -> None:
            self._membership = membership
            self._grants = list(grants or [])
            self._operation = operation

        def scalar_one_or_none(self):
            return self._operation if self._operation is not None else self._membership

        def scalars(self):
            return SimpleNamespace(all=lambda: list(self._grants))

    request = FreeAccessGrantRequest(
        tenant_id="tenant-1",
        user_id="user-1",
        capabilities=[Capability.SIGNALS_PRO],
        source="pilot-2026",
    )
    expected = build_grant_rows(request, tenant_id="tenant-1", operator_id="admin-1", idempotency_key="race-1")
    winner = EntitlementOperationModel(
        id="operation-winner",
        tenant_id="tenant-1",
        operator_id="admin-1",
        target_user_id="user-1",
        idempotency_key="race-1",
        request_hash=hashlib.sha256(
            json.dumps(
                request.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest(),
        grant_ids=json.dumps(["grant-winner"]),
        status="completed",
    )
    winner_grant = expected[0]
    winner_grant.id = "grant-winner"

    class _Session:
        def __init__(self) -> None:
            self.operation: EntitlementOperationModel | None = None
            self.winner = winner
            self.grants = [winner_grant]
            self.raced = False
            self.rollbacks = 0

        async def execute(self, statement):
            sql = str(statement)
            if "tenant_memberships" in sql:
                return _Result(membership=SimpleNamespace(status="active"))
            if "entitlement_operations" in sql:
                return _Result(operation=self.operation)
            return _Result(grants=self.grants)

        def add(self, value) -> None:
            if isinstance(value, EntitlementOperationModel):
                self.operation = value

        async def flush(self) -> None:
            if self.operation is not self.winner and not self.raced:
                self.raced = True
                self.operation = self.winner
                raise IntegrityError("duplicate operation", {}, Exception("duplicate"))

        async def rollback(self) -> None:
            self.rollbacks += 1

    session = _Session()
    response = await grant_free_access(
        request,
        idempotency_key="race-1",
        current_user={"sub": "admin-1"},
        context=TenantContext("tenant-1", "admin-1", frozenset({"admin"})),
        session=session,
    )

    assert response["idempotent_replay"] is True
    assert response["grant_ids"] == ["grant-winner"]
    assert session.rollbacks == 1


@pytest.mark.asyncio
async def test_free_access_fails_closed_when_race_winner_has_no_grants() -> None:
    request = FreeAccessGrantRequest(
        tenant_id="tenant-1",
        user_id="user-1",
        capabilities=[Capability.SIGNALS_PRO],
        source="pilot-2026",
    )
    winner = EntitlementOperationModel(
        id="operation-pending",
        tenant_id="tenant-1",
        operator_id="admin-1",
        target_user_id="user-1",
        idempotency_key="race-pending",
        request_hash=hashlib.sha256(
            json.dumps(
                request.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest(),
        status="pending",
    )

    class _Result:
        def __init__(self, *, membership=None, operation=None) -> None:
            self.membership = membership
            self.operation = operation

        def scalar_one_or_none(self):
            return self.operation if self.operation is not None else self.membership

        def scalars(self):
            return SimpleNamespace(all=lambda: [])

    class _Session:
        def __init__(self) -> None:
            self.operation: EntitlementOperationModel | None = None
            self.raced = False

        async def execute(self, statement):
            sql = str(statement)
            if "tenant_memberships" in sql:
                return _Result(membership=SimpleNamespace(status="active"))
            if "entitlement_operations" in sql:
                return _Result(operation=self.operation)
            return _Result()

        def add(self, value) -> None:
            if isinstance(value, EntitlementOperationModel):
                self.operation = value

        async def flush(self) -> None:
            if not self.raced:
                self.raced = True
                self.operation = winner
                raise IntegrityError("duplicate operation", {}, Exception("duplicate"))

        async def rollback(self) -> None:
            return None

    with pytest.raises(HTTPException) as exc_info:
        await grant_free_access(
            request,
            idempotency_key="race-pending",
            current_user={"sub": "admin-1"},
            context=TenantContext("tenant-1", "admin-1", frozenset({"admin"})),
            session=_Session(),
        )

    assert exc_info.value.status_code == 409
