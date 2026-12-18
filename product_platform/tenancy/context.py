from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class TenantContext:
    """Trusted request identity passed from the authentication boundary inward.

    Domain services must receive this object rather than a user/tenant id from
    request JSON. The API layer is responsible for constructing it from the
    validated token and membership lookup.
    """

    tenant_id: str
    subject_id: str
    roles: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if not self.tenant_id.strip():
            raise ValueError("tenant_id must not be empty")
        if not self.subject_id.strip():
            raise ValueError("subject_id must not be empty")

    @property
    def is_admin(self) -> bool:
        return "admin" in self.roles
