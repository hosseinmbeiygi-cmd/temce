import pytest

from product_platform.tenancy.claims import build_identity_claims


def test_identity_claims_carry_tenant_scope_for_every_access_token() -> None:
    claims = build_identity_claims("user-1", "iran-user", ["user"], "tenant-1")

    assert claims == {
        "sub": "user-1",
        "username": "iran-user",
        "roles": ["user"],
        "tenant_id": "tenant-1",
    }


def test_identity_claims_reject_missing_tenant_scope() -> None:
    with pytest.raises(ValueError, match="tenant_id"):
        build_identity_claims("user-1", "iran-user", ["user"], "")
