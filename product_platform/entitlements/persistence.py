from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from product_platform.entitlements.catalog import (
    Capability,
    EntitlementGrant,
    EntitlementSnapshot,
    GrantEffect,
)


def snapshot_from_records(
    tenant_id: str,
    plan_ids: Iterable[str],
    grants: Iterable[Mapping[str, Any]],
    plan_entitlements: Iterable[Mapping[str, Any]] = (),
) -> EntitlementSnapshot:
    """Translate DB/provider rows into the pure decision-engine snapshot."""
    parsed_grants = tuple(
        EntitlementGrant(
            capability=Capability(str(row["capability"])),
            effect=GrantEffect(str(row.get("effect", GrantEffect.ALLOW.value))),
            source=str(row["source"]),
            starts_at=row.get("starts_at"),
            ends_at=row.get("ends_at"),
            quota_limit=(int(row["quota_limit"]) if row.get("quota_limit") is not None else None),
        )
        for row in grants
    )
    effective_quotas: dict[Capability, int | None] = {}
    for row in plan_entitlements:
        capability = Capability(str(row["capability"]))
        quota_limit = row.get("quota_limit")
        normalized = int(quota_limit) if quota_limit is not None else None
        previous = effective_quotas.get(capability)
        if capability not in effective_quotas or previous is None:
            effective_quotas[capability] = normalized
        elif normalized is not None:
            effective_quotas[capability] = max(previous, normalized)

    for grant in parsed_grants:
        if grant.quota_limit is not None and grant.effect is GrantEffect.ALLOW:
            previous = effective_quotas.get(grant.capability)
            if previous is None:
                effective_quotas[grant.capability] = grant.quota_limit
            else:
                effective_quotas[grant.capability] = max(previous, grant.quota_limit)

    return EntitlementSnapshot(
        tenant_id=tenant_id,
        plan_ids=tuple(str(plan_id) for plan_id in plan_ids),
        grants=parsed_grants,
        quota_limits=tuple(effective_quotas.items()),
    )
