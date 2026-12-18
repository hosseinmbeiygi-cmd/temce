from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException


def _session_for_transition(*, approver_roles: str = "admin"):
    approver_result = MagicMock()
    approver_result.first.return_value = (
        SimpleNamespace(roles=approver_roles, is_active=True),
        SimpleNamespace(role="admin"),
    )
    version = SimpleNamespace(id="version-a", model_id="model-a", user_id="operator-a", stage="staging")
    version_result = MagicMock()
    version_result.scalar_one_or_none.return_value = version
    session = MagicMock()
    session.execute = AsyncMock(side_effect=[approver_result, version_result])
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.rollback = AsyncMock()
    return session, version


@pytest.mark.asyncio
async def test_transition_endpoint_uses_token_owner_and_tenant_admin_approver() -> None:
    from apps.api.endpoints.ml import MlLifecycleTransitionRequest, transition_model_lifecycle

    session, version = _session_for_transition()
    response = await transition_model_lifecycle(
        version_id="version-a",
        request=MlLifecycleTransitionRequest(
            target_stage="production",
            approval_actor_id="approver-b",
            reason="approved after isolated validation",
            metrics={"f1": 0.91},
        ),
        session=session,
        current_user={"sub": "operator-a", "roles": ["admin"]},
        context=SimpleNamespace(tenant_id="tenant-a"),
    )

    assert response.success is True
    assert response.data["stage"] == "production"
    assert version.stage == "production"
    session.commit.assert_awaited_once()
    # The lifecycle service gets the owner from the authenticated token, not
    # from a client-supplied owner_id field.
    version_statement = session.execute.await_args_list[1].args[0]
    assert "ml_model_versions.user_id" in str(version_statement)
    assert "ml_model_versions.tenant_id" in str(version_statement)
    assert "ml_model_versions.tenant_id IS NULL" not in str(version_statement)


@pytest.mark.asyncio
async def test_transition_endpoint_rejects_non_admin_approver_before_mutation() -> None:
    from apps.api.endpoints.ml import MlLifecycleTransitionRequest, transition_model_lifecycle

    session, _ = _session_for_transition(approver_roles="analyst")

    with pytest.raises(HTTPException) as exc_info:
        await transition_model_lifecycle(
            version_id="version-a",
            request=MlLifecycleTransitionRequest(
                target_stage="production",
                approval_actor_id="approver-b",
                reason="analyst approval is insufficient",
            ),
            session=session,
            current_user={"sub": "operator-a", "roles": ["admin"]},
            context=SimpleNamespace(tenant_id="tenant-a"),
        )

    assert exc_info.value.status_code == 403
    assert session.execute.await_count == 1
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_rollback_endpoint_requires_approval_and_commits() -> None:
    from apps.api.endpoints.ml import MlLifecycleRollbackRequest, rollback_model_lifecycle

    session, version = _session_for_transition()
    version.stage = "production"
    response = await rollback_model_lifecycle(
        version_id="version-a",
        request=MlLifecycleRollbackRequest(
            target_stage="archived",
            approval_actor_id="approver-b",
            reason="drift review approved rollback",
        ),
        session=session,
        current_user={"sub": "operator-a", "roles": ["admin"]},
        context=SimpleNamespace(tenant_id="tenant-a"),
    )

    assert response.success is True
    assert response.data["stage"] == "archived"
    assert version.stage == "archived"
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_lifecycle_events_endpoint_is_owner_scoped() -> None:
    from apps.api.endpoints.ml import list_model_lifecycle_events

    event = SimpleNamespace(
        id="event-a",
        model_version_id="version-a",
        model_id="model-a",
        owner_id="owner-a",
        tenant_id="tenant-a",
        actor_id="approver-b",
        action="approval",
        from_stage="staging",
        to_stage="production",
        reason="approved",
        metrics_json='{"f1":0.91}',
        drift_score=None,
        created_at=None,
    )
    result = MagicMock()
    result.scalars.return_value.all.return_value = [event]
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    response = await list_model_lifecycle_events(
        version_id="version-a",
        session=session,
        current_user={"sub": "owner-a", "roles": ["admin"]},
        context=SimpleNamespace(tenant_id="tenant-a"),
    )

    assert response.success is True
    assert response.data[0]["owner_id"] == "owner-a"
    assert response.data[0]["tenant_id"] == "tenant-a"
    statement = session.execute.await_args.args[0]
    assert "ml_model_lifecycle_events.owner_id" in str(statement)


@pytest.mark.asyncio
async def test_lifecycle_events_endpoint_does_not_adopt_null_tenant_rows() -> None:
    from apps.api.endpoints.ml import list_model_lifecycle_events

    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    await list_model_lifecycle_events(
        version_id="version-a",
        session=session,
        current_user={"sub": "owner-a", "roles": ["admin"]},
        context=SimpleNamespace(tenant_id="tenant-a"),
    )

    statement = str(session.execute.await_args.args[0])
    assert "ml_model_lifecycle_events.tenant_id" in statement
    assert "ml_model_lifecycle_events.tenant_id IS NULL" not in statement
