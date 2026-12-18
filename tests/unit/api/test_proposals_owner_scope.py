from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from apps.api.endpoints.proposals import create_proposal, list_proposals


@pytest.mark.asyncio
async def test_create_proposal_uses_token_subject_not_client_id_field() -> None:
    service = AsyncMock()
    service.create_proposal.return_value = {"id": "prop-1", "status": "pending"}

    result = await create_proposal(
        body={"strategy_name": "covered-call"},
        svc=service,
        user={"sub": "user-a", "id": "attacker-supplied"},
    )

    assert result.success is True
    assert service.create_proposal.await_args.kwargs["user_id"] == "user-a"


@pytest.mark.asyncio
async def test_list_proposals_passes_owner_scope_to_service() -> None:
    service = AsyncMock()
    service.list_proposals.return_value = {"items": [], "total": 0}

    await list_proposals(
        status="pending",
        page=1,
        page_size=20,
        svc=service,
        user={"sub": "user-a", "roles": []},
    )

    assert service.list_proposals.await_args.kwargs["owner_id"] == "user-a"
