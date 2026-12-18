import pytest
from fastapi import HTTPException

from apps.api.dependencies import build_tenant_context


def test_build_tenant_context_requires_tenant_claim_and_uses_token_subject() -> None:
    context = build_tenant_context(
        {"sub": "user-1", "tenant_id": "tenant-1", "roles": ["viewer"]},
        membership_role="member",
    )

    assert context.tenant_id == "tenant-1"
    assert context.subject_id == "user-1"
    assert context.roles == frozenset({"viewer", "member"})


def test_build_tenant_context_rejects_missing_or_invalid_tenant_claim() -> None:
    with pytest.raises(HTTPException, match="Tenant context required"):
        build_tenant_context({"sub": "user-1", "roles": ["viewer"]}, membership_role="member")

    with pytest.raises(HTTPException, match="Tenant context required"):
        build_tenant_context({"sub": "user-1", "tenant_id": "", "roles": ["viewer"]}, membership_role="member")
