from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.dependencies import (
    current_user_id,
    get_current_user,
    get_db_session,
    get_tenant_context,
    require_roles,
)
from core.ids import new_id
from models.audit_log import AuditLogModel
from models.product_platform import (
    EntitlementGrantModel,
    EntitlementOperationModel,
    TenantMembershipModel,
)
from product_platform.entitlements.catalog import Capability
from product_platform.entitlements.grants import FreeAccessGrantRequest as DomainGrantRequest
from product_platform.entitlements.grants import build_free_access_grant

router = APIRouter()

_FREE_ACCESS_SOURCE_MAX_LENGTH = 160
_FREE_ACCESS_IDEMPOTENCY_KEY_MAX_LENGTH = 64


class FreeAccessGrantRequest(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=50)
    user_id: str = Field(min_length=1, max_length=50)
    capabilities: list[Capability] = Field(min_length=1, max_length=30)
    source: str = Field(min_length=1, max_length=120)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    quota_limit: int | None = Field(default=None, ge=0)


def _db_datetime(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=None) if value is not None and value.tzinfo is not None else value


def _free_access_source(
    *,
    operator_id: str,
    idempotency_key: str,
    capability: Capability,
    request: FreeAccessGrantRequest,
) -> str:
    """Build a bounded, replay-discoverable source identifier.

    The operation prefix remains human-readable because replay lookup relies
    on it.  Only the user-controlled reason and target are compacted when the
    database column limit would otherwise be exceeded; the full request is
    still covered by ``request_hash`` on the durable operation record.
    """
    if len(idempotency_key) > _FREE_ACCESS_IDEMPOTENCY_KEY_MAX_LENGTH:
        raise ValueError("idempotency_key is too long")
    prefix = f"free-access:{operator_id}:{idempotency_key}:{capability.value}:"
    suffix = f"{request.source}:{request.user_id}"
    candidate = prefix + suffix
    if len(candidate) <= _FREE_ACCESS_SOURCE_MAX_LENGTH:
        return candidate
    digest = hashlib.sha256(suffix.encode("utf-8")).hexdigest()[:24]
    compacted = f"{prefix}sha256-{digest}"
    if len(compacted) > _FREE_ACCESS_SOURCE_MAX_LENGTH:
        raise ValueError("free-access source identity is too long")
    return compacted


def build_grant_rows(
    request: FreeAccessGrantRequest,
    *,
    tenant_id: str,
    operator_id: str,
    idempotency_key: str,
) -> list[EntitlementGrantModel]:
    if request.tenant_id != tenant_id:
        raise ValueError("tenant_id mismatch")
    rows: list[EntitlementGrantModel] = []
    for capability in request.capabilities:
        grant = build_free_access_grant(
            DomainGrantRequest(
                capability=capability,
                source=f"{operator_id}:{idempotency_key}:{capability.value}:{request.source}",
                starts_at=request.starts_at,
                ends_at=request.ends_at,
                quota_limit=request.quota_limit,
            )
        )
        rows.append(
            EntitlementGrantModel(
                id=new_id("grant") or uuid.uuid4().hex,
                tenant_id=tenant_id,
                user_id=request.user_id,
                subscription_id=None,
                capability=grant.capability.value,
                effect=grant.effect.value,
                source=_free_access_source(
                    operator_id=operator_id,
                    idempotency_key=idempotency_key,
                    capability=capability,
                    request=request,
                ),
                starts_at=_db_datetime(grant.starts_at),
                ends_at=_db_datetime(grant.ends_at),
                quota_limit=grant.quota_limit,
            )
        )
    return rows


def _free_access_request_hash(request: FreeAccessGrantRequest) -> str:
    payload = request.model_dump(mode="json")
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _free_access_replay(operation: EntitlementOperationModel) -> dict[str, object]:
    try:
        grant_ids = json.loads(operation.grant_ids or "[]")
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=409, detail="Free-access operation record is invalid") from exc
    if operation.status != "completed" or not isinstance(grant_ids, list) or not all(
        isinstance(grant_id, str) for grant_id in grant_ids
    ):
        raise HTTPException(status_code=409, detail="Free-access operation is incomplete")
    return {"grant_ids": grant_ids, "idempotent_replay": True}


@router.post("/free-access", dependencies=[Depends(require_roles("admin"))])
async def grant_free_access(
    request: FreeAccessGrantRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: dict = Depends(get_current_user),
    context=Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, object]:
    """Grant selected capabilities to a user without creating a paid subscription."""
    if request.tenant_id != context.tenant_id:
        raise HTTPException(status_code=403, detail="Tenant context mismatch")
    if idempotency_key is None:
        raise HTTPException(status_code=400, detail="Idempotency-Key is required")
    key = idempotency_key.strip()
    if not key:
        raise HTTPException(status_code=400, detail="Idempotency-Key is required")
    if len(key) > _FREE_ACCESS_IDEMPOTENCY_KEY_MAX_LENGTH:
        raise HTTPException(status_code=422, detail="Idempotency-Key is too long")

    membership = (
        await session.execute(
            select(TenantMembershipModel).where(
                TenantMembershipModel.tenant_id == request.tenant_id,
                TenantMembershipModel.user_id == request.user_id,
                TenantMembershipModel.status == "active",
            )
        )
    ).scalar_one_or_none()
    if membership is None:
        raise HTTPException(status_code=404, detail="Active tenant membership required")
    operator_id = current_user_id(current_user)
    request_hash = _free_access_request_hash(request)
    try:
        rows = build_grant_rows(
            request,
            tenant_id=request.tenant_id,
            operator_id=operator_id,
            idempotency_key=key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    operation = (
        await session.execute(
            select(EntitlementOperationModel).where(
                EntitlementOperationModel.tenant_id == request.tenant_id,
                EntitlementOperationModel.operator_id == operator_id,
                EntitlementOperationModel.idempotency_key == key,
            )
        )
    ).scalar_one_or_none()
    operation_claimed = operation is None
    if operation_claimed:
        operation = EntitlementOperationModel(
            id=new_id("entitlement-operation") or uuid.uuid4().hex,
            tenant_id=request.tenant_id,
            operator_id=operator_id,
            target_user_id=request.user_id,
            idempotency_key=key,
            request_hash=request_hash,
            status="pending",
        )
        session.add(operation)
        try:
            await session.flush()
        except IntegrityError:
            # A concurrent request won the unique operation key. Its commit is
            # now visible after the rollback; replay it instead of duplicating
            # grants. An outer request transaction is dedicated to this write.
            await session.rollback()
            operation = (
                await session.execute(
                    select(EntitlementOperationModel).where(
                        EntitlementOperationModel.tenant_id == request.tenant_id,
                        EntitlementOperationModel.operator_id == operator_id,
                        EntitlementOperationModel.idempotency_key == key,
                    )
                )
            ).scalar_one_or_none()
            if operation is None:
                raise
            operation_claimed = False

    if operation is None:
        raise HTTPException(status_code=409, detail="Free-access operation could not be claimed")
    if operation.target_user_id != request.user_id or operation.request_hash != request_hash:
        raise HTTPException(status_code=409, detail="Idempotency-Key was already used with a different grant payload")

    operation_prefix = f"free-access:{operator_id}:{key}:"
    existing_rows = list(
        (
            await session.execute(
                select(EntitlementGrantModel).where(
                    EntitlementGrantModel.tenant_id == request.tenant_id,
                    EntitlementGrantModel.user_id == request.user_id,
                    EntitlementGrantModel.source.startswith(operation_prefix, autoescape=True),
                )
            )
        )
        .scalars()
        .all()
    )
    if existing_rows:
        expected_sources = {row.source for row in rows}
        existing_sources = {row.source for row in existing_rows}
        if existing_sources != expected_sources:
            raise HTTPException(
                status_code=409,
                detail="Idempotency-Key was already used with a different grant payload",
            )
        operation.status = "completed"
        operation.grant_ids = json.dumps([row.id for row in existing_rows], ensure_ascii=False)
        session.add(operation)
        await session.flush()
        replay = _free_access_replay(operation)
        return {
            "success": True,
            "tenant_id": request.tenant_id,
            "user_id": request.user_id,
            **replay,
        }

    if not operation_claimed:
        raise HTTPException(status_code=409, detail="Free-access operation has no persisted grants")

    for row in rows:
        session.add(row)
        session.add(
            AuditLogModel(
                id=new_id("audit") or uuid.uuid4().hex,
                tenant_id=row.tenant_id,
                action="entitlement.free_access.granted",
                entity_type="entitlement_grant",
                entity_id=row.id,
                actor=current_user_id(current_user),
                changes=json.dumps(
                    {
                        "tenant_id": row.tenant_id,
                        "user_id": row.user_id,
                        "capability": row.capability,
                        "source": row.source,
                    },
                    ensure_ascii=False,
                ),
            )
        )
    operation.status = "completed"
    operation.grant_ids = json.dumps([r.id for r in rows], ensure_ascii=False)
    session.add(operation)
    await session.flush()
    return {
        "success": True,
        "tenant_id": request.tenant_id,
        "user_id": request.user_id,
        "grant_ids": [r.id for r in rows],
        "idempotent_replay": False,
    }


@router.delete("/free-access/{grant_id}", dependencies=[Depends(require_roles("admin"))])
async def revoke_free_access(
    grant_id: str,
    context=Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, object]:
    row = (
        await session.execute(
            select(EntitlementGrantModel).where(
                EntitlementGrantModel.id == grant_id,
                EntitlementGrantModel.tenant_id == context.tenant_id,
                EntitlementGrantModel.source.like("free-access:%"),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Free access grant not found")
    row.ends_at = datetime.now(UTC).replace(tzinfo=None)
    session.add(
        AuditLogModel(
            id=new_id("audit") or uuid.uuid4().hex,
            tenant_id=row.tenant_id,
            action="entitlement.free_access.revoked",
            entity_type="entitlement_grant",
            entity_id=row.id,
            actor=str(context.subject_id),
            changes=json.dumps({"tenant_id": row.tenant_id}, ensure_ascii=False),
        )
    )
    await session.flush()
    return {"success": True, "grant_id": grant_id, "revoked": True}
