from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from services.proposal_service import ProposalService


def _compiled_params(statement):
    return statement.compile(dialect=postgresql.dialect()).params


@pytest.mark.asyncio
async def test_list_proposals_scopes_to_authenticated_owner() -> None:
    session = AsyncMock()
    session.execute.return_value = type("Result", (), {"scalars": lambda self: type("Rows", (), {"all": lambda self: []})()})()

    await ProposalService(session).list_proposals(owner_id="user-a")

    statement = session.execute.await_args.args[0]
    params = _compiled_params(statement)
    assert "user-a" in params.values()
    assert "proposals.user_id" in str(statement)


@pytest.mark.asyncio
async def test_approve_does_not_find_another_owners_proposal() -> None:
    session = AsyncMock()
    session.execute.return_value = type("Result", (), {"scalar_one_or_none": lambda self: None})()

    with pytest.raises(ValueError, match="not found"):
        await ProposalService(session).approve_proposal(
            proposal_id="prop-b",
            approver_id="user-a",
            owner_id="user-a",
        )

    statement = session.execute.await_args.args[0]
    params = _compiled_params(statement)
    assert "prop-b" in params.values()
    assert "user-a" in params.values()


@pytest.mark.asyncio
async def test_reject_does_not_find_another_owners_proposal() -> None:
    session = AsyncMock()
    session.execute.return_value = type("Result", (), {"scalar_one_or_none": lambda self: None})()

    with pytest.raises(ValueError, match="not found"):
        await ProposalService(session).reject_proposal(
            proposal_id="prop-b",
            rejector_id="user-a",
            reason="not mine",
            owner_id="user-a",
        )

    statement = session.execute.await_args.args[0]
    params = _compiled_params(statement)
    assert "prop-b" in params.values()
    assert "user-a" in params.values()
