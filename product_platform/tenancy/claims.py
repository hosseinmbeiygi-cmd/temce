from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def build_identity_claims(
    subject_id: str,
    username: str,
    roles: Iterable[str],
    tenant_id: str,
) -> dict[str, Any]:
    """Build the minimum access-token identity shared by every API replica."""
    if not subject_id.strip():
        raise ValueError("subject_id must not be empty")
    if not username.strip():
        raise ValueError("username must not be empty")
    if not tenant_id.strip():
        raise ValueError("tenant_id must not be empty")
    normalized_roles = [str(role).strip() for role in roles if str(role).strip()]
    return {
        "sub": subject_id,
        "username": username,
        "roles": normalized_roles,
        "tenant_id": tenant_id,
    }
