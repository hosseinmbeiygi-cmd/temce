"""Durable, owner-scoped ML registry lifecycle operations.

The caller owns the surrounding transaction. These functions flush changes so
the caller can commit or roll back the version change and its audit event as a
single unit. Production promotion and rollback require an explicit,
independent approval actor; no automatic promotion or rollback policy is
applied here.
"""

from __future__ import annotations

import json
import math
from typing import Any
from uuid import uuid4

from core.database import and_, select
from domain.common.enum_types import ModelStage
from domain.ml.rules import validate_model_stage_transition
from models.ml import MlModelLifecycleEventModel, MlModelVersionModel


class LifecycleTransitionError(ValueError):
    """Raised when a model lifecycle operation cannot be safely applied."""


def _required(value: str, field: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise LifecycleTransitionError(f"{field} is required")
    return normalized


def _metrics_json(metrics: dict[str, Any] | None) -> str | None:
    if metrics is None:
        return None
    try:
        return json.dumps(metrics, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise LifecycleTransitionError("metrics must be finite JSON") from exc


def _stage(value: str, field: str) -> ModelStage:
    try:
        return ModelStage(str(value))
    except ValueError as exc:
        raise LifecycleTransitionError(f"invalid {field}") from exc


async def _owned_version(
    session: Any,
    *,
    version_id: str,
    owner_id: str,
    tenant_id: str | None = None,
) -> Any:
    owner_scope = MlModelVersionModel.user_id == _required(owner_id, "owner_id")
    if tenant_id:
        owner_scope = and_(
            owner_scope,
            MlModelVersionModel.tenant_id == tenant_id,
        )
    statement = select(MlModelVersionModel).where(
        MlModelVersionModel.id == _required(version_id, "version_id"),
        # Public/legacy rows (NULL owner) are deliberately immutable here.
        owner_scope,
    ).with_for_update()
    result = await session.execute(statement)
    version = result.scalar_one_or_none()
    if version is None:
        raise LifecycleTransitionError("model version not found or not owned")
    return version


async def transition_model_version(
    session: Any,
    *,
    version_id: str,
    owner_id: str,
    actor_id: str,
    tenant_id: str | None = None,
    approval_actor_id: str | None = None,
    target_stage: str,
    reason: str,
    metrics: dict[str, Any] | None = None,
) -> str:
    """Transition an owned model version and append its audit event.

    This function does not commit. Direct development-to-production and all
    other transitions outside the domain graph are rejected fail-closed.
    Production promotion and production rollback additionally require a
    distinct ``approval_actor_id`` and append an approval event first.
    """

    version = await _owned_version(
        session,
        version_id=version_id,
        owner_id=owner_id,
        tenant_id=tenant_id,
    )
    actor = _required(actor_id, "actor_id")
    rationale = _required(reason, "reason")
    current = _stage(version.stage or ModelStage.DEVELOPMENT.value, "current_stage")
    target = _stage(target_stage, "target_stage")
    if not validate_model_stage_transition(current, target):
        raise LifecycleTransitionError("invalid model stage transition")

    requires_approval = target is ModelStage.PRODUCTION or (
        current is ModelStage.PRODUCTION
        and target in (ModelStage.ARCHIVED, ModelStage.DEPRECATED)
    )
    if requires_approval:
        approver = _required(approval_actor_id or "", "approval_actor_id")
        if approver == actor:
            raise LifecycleTransitionError("approval_actor_id must differ from actor_id")
        session.add(
            MlModelLifecycleEventModel(
                id=uuid4().hex,
                model_version_id=version.id,
                model_id=version.model_id,
                owner_id=owner_id,
                tenant_id=tenant_id,
                actor_id=approver,
                action="approval",
                from_stage=current.value,
                to_stage=target.value,
                reason=rationale,
                metrics_json=_metrics_json(metrics),
            )
        )

    version.stage = target.value
    session.add(
        MlModelLifecycleEventModel(
            id=uuid4().hex,
            model_version_id=version.id,
            model_id=version.model_id,
            owner_id=owner_id,
            tenant_id=tenant_id,
            actor_id=actor,
            action="stage_transition",
            from_stage=current.value,
            to_stage=target.value,
            reason=rationale,
            metrics_json=_metrics_json(metrics),
        )
    )
    await session.flush()
    return target.value


async def rollback_model_version(
    session: Any,
    *,
    version_id: str,
    owner_id: str,
    actor_id: str,
    tenant_id: str | None = None,
    approval_actor_id: str,
    reason: str,
    target_stage: str = ModelStage.ARCHIVED.value,
    metrics: dict[str, Any] | None = None,
) -> str:
    """Explicitly archive/deprecate an owned production version.

    This is an operator-driven action. Drift observations alone never invoke
    it, and the target is restricted to terminal lifecycle stages.
    """

    target = _stage(target_stage, "target_stage")
    if target not in (ModelStage.ARCHIVED, ModelStage.DEPRECATED):
        raise LifecycleTransitionError("rollback target must be archived or deprecated")
    return await transition_model_version(
        session,
        version_id=version_id,
        owner_id=owner_id,
        tenant_id=tenant_id,
        actor_id=actor_id,
        approval_actor_id=approval_actor_id,
        target_stage=target.value,
        reason=reason,
        metrics=metrics,
    )


async def record_model_drift(
    session: Any,
    *,
    version_id: str,
    model_id: str,
    owner_id: str,
    actor_id: str,
    tenant_id: str | None = None,
    drift_score: float,
    reason: str,
    metrics: dict[str, Any] | None = None,
) -> MlModelLifecycleEventModel:
    """Append an owner-scoped drift observation without changing model stage."""

    if not isinstance(drift_score, (int, float)) or not math.isfinite(float(drift_score)):
        raise LifecycleTransitionError("drift_score must be finite")
    version = await _owned_version(
        session,
        version_id=version_id,
        owner_id=owner_id,
        tenant_id=tenant_id,
    )
    if version.model_id != _required(model_id, "model_id"):
        raise LifecycleTransitionError("model version does not belong to model")

    event = MlModelLifecycleEventModel(
        id=uuid4().hex,
        model_version_id=version.id,
        model_id=version.model_id,
        owner_id=owner_id,
        tenant_id=tenant_id,
        actor_id=_required(actor_id, "actor_id"),
        action="drift_observed",
        reason=_required(reason, "reason"),
        metrics_json=_metrics_json(metrics),
        drift_score=float(drift_score),
    )
    session.add(event)
    await session.flush()
    return event
