from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum


class Capability(StrEnum):
    """Stable product capability keys; route names are deliberately excluded."""

    MARKET_READ_BASIC = "market.read.basic"
    MARKET_READ_REALTIME = "market.read.realtime"
    SIGNALS_BASIC = "signals.basic"
    SIGNALS_PRO = "signals.pro"
    BACKTEST_BASIC = "backtest.basic"
    BACKTEST_PRO = "backtest.pro"
    ALERTS_BASIC = "alerts.basic"
    ALERTS_CUSTOM = "alerts.custom"
    REPORTS_EXPORT = "reports.export"
    ML_PREDICT = "ml.predict"
    ML_TRAIN = "ml.train"
    API_ACCESS = "api.access"


class GrantEffect(StrEnum):
    ALLOW = "allow"
    DENY = "deny"


@dataclass(frozen=True, slots=True)
class EntitlementGrant:
    capability: Capability
    effect: GrantEffect
    source: str
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    quota_limit: int | None = None

    @classmethod
    def allow(
        cls,
        capability: Capability,
        *,
        source: str,
        starts_at: datetime | None = None,
        ends_at: datetime | None = None,
        quota_limit: int | None = None,
    ) -> EntitlementGrant:
        return cls(capability, GrantEffect.ALLOW, source, starts_at, ends_at, quota_limit)

    @classmethod
    def deny(
        cls,
        capability: Capability,
        *,
        source: str,
        starts_at: datetime | None = None,
        ends_at: datetime | None = None,
        quota_limit: int | None = None,
    ) -> EntitlementGrant:
        return cls(capability, GrantEffect.DENY, source, starts_at, ends_at, quota_limit)

    def active_at(self, moment: datetime) -> bool:
        bounds = (self.starts_at, self.ends_at)
        has_mixed_timezone = any(
            bound is not None and (bound.tzinfo is None) != (moment.tzinfo is None) for bound in bounds
        )
        if has_mixed_timezone:
            moment = moment.replace(tzinfo=None)
            bounds = tuple(bound.replace(tzinfo=None) if bound is not None else None for bound in bounds)
        starts_at, ends_at = bounds
        if starts_at is not None and moment < starts_at:
            return False
        return ends_at is None or moment < ends_at


@dataclass(frozen=True, slots=True)
class Plan:
    plan_id: str
    capabilities: frozenset[Capability]


# Seed catalog: most read/analysis primitives are free; expensive, realtime,
# training and high-volume access are explicit paid capabilities.
FREE_CAPABILITIES = frozenset(
    {
        Capability.MARKET_READ_BASIC,
        Capability.SIGNALS_BASIC,
        Capability.BACKTEST_BASIC,
        Capability.ALERTS_BASIC,
        Capability.REPORTS_EXPORT,
        Capability.API_ACCESS,
    }
)
PRO_CAPABILITIES = frozenset(
    {
        *FREE_CAPABILITIES,
        Capability.MARKET_READ_REALTIME,
        Capability.SIGNALS_PRO,
        Capability.BACKTEST_PRO,
        Capability.ALERTS_CUSTOM,
        Capability.ML_PREDICT,
    }
)

PLANS: dict[str, Plan] = {
    "free": Plan("free", FREE_CAPABILITIES),
    "pro": Plan("pro", PRO_CAPABILITIES),
    "institutional": Plan("institutional", frozenset({*PRO_CAPABILITIES, Capability.ML_TRAIN})),
}


@dataclass(frozen=True, slots=True)
class EntitlementSnapshot:
    tenant_id: str
    plan_ids: tuple[str, ...]
    grants: tuple[EntitlementGrant, ...] = ()
    quota_limits: tuple[tuple[Capability, int | None], ...] = ()

    @classmethod
    def for_plan(cls, plan_id: str, *, tenant_id: str) -> EntitlementSnapshot:
        if plan_id not in PLANS:
            raise ValueError(f"unknown plan: {plan_id}")
        return cls(tenant_id=tenant_id, plan_ids=(plan_id,))

    def with_grant(self, grant: EntitlementGrant) -> EntitlementSnapshot:
        return replace(self, grants=(*self.grants, grant))

    def quota_for(self, capability: Capability) -> int | None:
        """Return the effective quota; ``None`` means unlimited/not configured."""
        for key, limit in self.quota_limits:
            if key is capability:
                return limit
        return None
