"""Tenant isolation regressions for approval proposals and audit rows."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql

from services.proposal_service import ProposalService


def _params(statement):
    return statement.compile(dialect=postgresql.dialect()).params


@pytest.mark.asyncio
async def test_admin_owner_scope_still_cannot_cross_tenant() -> None:
    session = AsyncMock()
    session.execute.return_value = type(
        "Result", (), {"scalars": lambda self: type("Rows", (), {"all": lambda self: []})()}
    )()

    await ProposalService(session, tenant_id="tenant-a").list_proposals(owner_id=None)

    statement = session.execute.await_args.args[0]
    params = _params(statement)
    assert "proposals.tenant_id" in str(statement)
    assert "tenant-a" in params.values()


@pytest.mark.asyncio
async def test_new_proposal_carries_trusted_tenant_id() -> None:
    session = AsyncMock()
    proposal = None

    def capture(value):
        nonlocal proposal
        proposal = value

    session.add = MagicMock(side_effect=capture)
    session.refresh.return_value = None

    await ProposalService(session, tenant_id="tenant-a").create_proposal(
        user_id="user-a", strategy_name="demo"
    )

    assert proposal is not None
    assert proposal.tenant_id == "tenant-a"


def test_proposal_tenant_migration_is_additive_and_legacy_safe() -> None:
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "migrations/versions/0177_proposal_tenant_scope.py"
    source = path.read_text(encoding="utf-8")
    assert 'revision = "0177_proposal_tenant_scope"' in source
    assert 'down_revision = "0176_watchlist_tenant_scope"' in source
    assert "proposals ADD COLUMN IF NOT EXISTS tenant_id" in source
    assert "proposal_audit ADD COLUMN IF NOT EXISTS tenant_id" in source
    assert "DROP TABLE" not in source.upper()
