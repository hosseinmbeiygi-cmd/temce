from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from product_platform.entitlements.catalog import (
    PLANS,
    Capability,
    EntitlementSnapshot,
    GrantEffect,
)
from product_platform.tenancy.context import TenantContext


@dataclass(frozen=True, slots=True)
class EntitlementDecision:
    capability: Capability
    allowed: bool
    reason: str


class EntitlementService:
    """Pure decision engine; persistence and billing adapters stay outside it."""

    def check(
        self,
        context: TenantContext,
        snapshot: EntitlementSnapshot,
        capability: Capability,
        now: datetime | None = None,
    ) -> EntitlementDecision:
        if context.tenant_id != snapshot.tenant_id:
            raise ValueError("tenant context does not match entitlement snapshot")

        moment = now or datetime.now(UTC)
        active = [grant for grant in snapshot.grants if grant.capability == capability and grant.active_at(moment)]

        # Explicit compliance/safety denies always win over plan membership.
        for grant in active:
            if grant.effect == GrantEffect.DENY:
                return EntitlementDecision(capability, False, f"deny:{grant.source}")

        if context.is_admin:
            return EntitlementDecision(capability, True, "role:admin")

        for plan_id in snapshot.plan_ids:
            plan = PLANS.get(plan_id)
            if plan is not None and capability in plan.capabilities:
                return EntitlementDecision(capability, True, f"plan:{plan_id}")

        for grant in active:
            if grant.effect == GrantEffect.ALLOW:
                return EntitlementDecision(capability, True, f"grant:{grant.source}")

        return EntitlementDecision(capability, False, "not_entitled")
