from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime
from typing import Any, TypeVar

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from core.cache import get_cache
from core.config import settings
from core.logging import get_logger
from core.security.tokens import (
    decode_access_token,
    is_token_revoked,
    is_user_session_revoked,
)
from product_platform.entitlements.catalog import Capability
from product_platform.entitlements.persistence import snapshot_from_records
from product_platform.entitlements.service import EntitlementDecision, EntitlementService
from product_platform.tenancy.context import TenantContext

logger = get_logger(__name__)

S = TypeVar("S")


# 🔧 PostgreSQL connection via dependency injection
# This is now using settings.database_url from core.config


async def _reject_if_revoked(payload: dict[str, Any]) -> dict[str, Any]:
    """Reject a decoded token if its jti is revoked or a password change ended it.

    The second check (SEC-07) covers *all* sessions of the user: a password
    change writes a cutoff, so every access token issued before it is rejected
    even though only the current request's token was blacklisted by jti.
    """
    if await is_token_revoked(payload.get("jti")):
        raise HTTPException(status_code=401, detail="Token has been revoked")
    if await is_user_session_revoked(payload.get("sub"), payload.get("iat")):
        raise HTTPException(
            status_code=401, detail="Session ended by a password change — sign in again"
        )
    return payload


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """Request-scoped primary session (commit on success, rollback on error).

    Uses ``session_scope`` directly: forwarding an inner async generator with
    ``async for`` would bypass its rollback branch, because closing an async
    generator sends ``GeneratorExit`` to the outer frame rather than throwing
    the handler exception into the inner one.
    """
    from core.database import session_scope

    async with session_scope() as session:
        yield session


async def get_replica_session() -> AsyncGenerator[AsyncSession, None]:
    """Q2 P1: replica for read-only endpoints (falls back to primary)."""
    from core.database import session_scope

    async with session_scope(readonly=True) as session:
        yield session


# ── Read-only (replica-backed) service factories ───────────────────────────
# Audit CFG-05: the replica was configured but never injected, so read-only
# handlers silently kept using the primary. Every service a GET handler in a
# read-only router resolves must come from here; the write path keeps the
# ``get_*_service`` primary factories above.


def get_replica_brsapi_query_service(session: AsyncSession = Depends(get_replica_session)) -> Any:
    from brsapi.services.query_service import BrsApiQueryService

    return BrsApiQueryService(session=session)


def get_replica_analytics_service(session: AsyncSession = Depends(get_replica_session)) -> Any:
    from services.analytics_service import AnalyticsService

    return AnalyticsService(session=session)


def get_replica_screener_service(session: AsyncSession = Depends(get_replica_session)) -> Any:
    from services.screener_service import ScreenerService

    return ScreenerService(session=session)


def get_service(service_factory: Callable[..., S]) -> Callable[..., S]:
    """Generic FastAPI dependency factory for session-scoped services.

    Replaces the ~30 one-line ``get_*_service`` wrappers. Usage:

        SymbolService = get_service("services.symbol_service:SymbolService")
        router.get("/x", dependencies=[Depends(SymbolService)])

    Or, when the service needs both DB session and BrsApi client:

        TradeService = get_service(
            "services.trade_service:TradeService",
            extra_deps={"brsapi_query_service": "brsapi.services.query_service:BrsApiQueryService",
                        "brsapi_client": "brsapi.client:get_client_async"},
        )

    Lazy import path avoids the multi-second import cost at module load.
    The factory is memoized per import-path so the same dependency is reused.
    """
    # Memoize on the callable identity; FastAPI calls the dep per request.
    # We resolve imports lazily inside the inner function so that the heavy
    # services are not imported until the first request reaches an endpoint.
    if not isinstance(service_factory, str) or ":" not in service_factory:
        raise ValueError("get_service requires a 'module.path:ClassName' string")
    module_path, _, class_name = service_factory.partition(":")

    def _dep(session: AsyncSession = Depends(get_db_session)) -> S:
        import importlib

        mod = importlib.import_module(module_path)
        cls = getattr(mod, class_name)
        return cls(session=session)

    return _dep


def get_symbol_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.symbol_service import SymbolService

    return SymbolService(session=session)


def get_instrument_import_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from repositories.instrument_repository import InstrumentRepository
    from services.instrument_import_service import InstrumentImportService

    return InstrumentImportService(repo=InstrumentRepository(session=session))


def get_quote_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.quote_service import QuoteService

    return QuoteService(session=session)


def get_brsapi_query_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from brsapi.services.query_service import BrsApiQueryService

    return BrsApiQueryService(session=session)


async def get_brsapi_client() -> Any:
    """Lazily resolve the BrsApi HTTP client singleton."""
    from brsapi.client import get_client

    return await get_client()


def get_market_service(
    session: AsyncSession = Depends(get_db_session),
    brsapi: Any = Depends(get_brsapi_query_service),
    client: Any = Depends(get_brsapi_client),
) -> Any:
    from services.market_service import MarketService

    return MarketService(session=session, brsapi_query_service=brsapi, brsapi_client=client)


def get_analytics_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.analytics_service import AnalyticsService

    return AnalyticsService(session=session)


def get_recommendation_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.recommendation_service import RecommendationService

    return RecommendationService(session=session)


def get_codal_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.codal_service import CodalService

    return CodalService(session=session)


def get_codal_financial_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.codal_financial_service import CodalFinancialService

    return CodalFinancialService(session=session)


def get_codal_financial_import_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.codal_financial_import_service import CodalFinancialImportService

    return CodalFinancialImportService(session=session)


def get_news_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.news_service import NewsService

    return NewsService(session=session)


def get_smart_money_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.smart_money_service import SmartMoneyService

    return SmartMoneyService(session=session)


def get_market_calculation_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from repositories.market_calculation_repository import SqlAlchemyMarketCalculationRepository
    from services.market_calculations.service import MarketCalculationService

    return MarketCalculationService(SqlAlchemyMarketCalculationRepository(session))


def get_trade_service(
    brsapi: Any = Depends(get_brsapi_query_service),
    client: Any = Depends(get_brsapi_client),
) -> Any:
    from services.trade_service import TradeService

    return TradeService(brsapi_query_service=brsapi, brsapi_client=client)


def get_orderbook_service(
    session: AsyncSession = Depends(get_db_session),
    brsapi: Any = Depends(get_brsapi_query_service),
    client: Any = Depends(get_brsapi_client),
) -> Any:
    from services.orderbook_service import OrderBookService

    return OrderBookService(session=session, brsapi_query_service=brsapi, brsapi_client=client)


def get_macro_service(
    brsapi: Any = Depends(get_brsapi_query_service),
    client: Any = Depends(get_brsapi_client),
) -> Any:
    from services.macro_service import MacroService

    return MacroService(brsapi_query_service=brsapi, brsapi_client=client)


async def get_current_user(authorization: str = Header("")) -> dict[str, Any]:
    from apps.api.auth import _auth_required
    from core.logging import get_logger
    logger = get_logger(__name__)

    # The flag's polarity lives in apps.api.auth so this helper, the API-key
    # check and the WebSocket handshake cannot disagree (audit SEC-01). The
    # old inline test treated *falsy* values as "disabled", which made the
    # documented AUTH_DISABLED=false a fail-open bypass.
    if not _auth_required():
        logger.debug("AUTH_DISABLED is enabled, returning anonymous user")
        return {"anonymous": True, "roles": []}

    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(status_code=401, detail="Not authenticated")
    token = parts[1]
    try:
        payload = decode_access_token(token)
        if payload.get("type") == "refresh":
            raise HTTPException(status_code=401, detail="Invalid token type")
        return await _reject_if_revoked(payload)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid or expired token")


async def get_optional_user(authorization: str = Header("")) -> dict[str, Any] | None:
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1]
    try:
        payload = decode_access_token(token)
        if payload.get("type") == "refresh":
            return None
        if await is_token_revoked(payload.get("jti")):
            return None
        if await is_user_session_revoked(payload.get("sub"), payload.get("iat")):
            return None
        return payload
    except Exception as e:
        logger.debug("Optional user token invalid: %s", e)
        return None


# Canonical required-auth dependency name used by routers.
# Alias of get_current_user: raises 401 when no valid Bearer token is present.
get_current_active_user = get_current_user


def current_user_id(current_user: dict[str, Any]) -> str:
    """Stable identity for ownership checks.

    Access tokens carry ``sub``; the test fixtures and a few legacy payloads
    use ``user_id``. Both are accepted. Raises 403 (not 401) when neither field
    is present so callers that use this as an ownership filter cannot silently
    widen the filter to match the empty string "" in the database (HTTP-09).
    """
    uid = str(current_user.get("sub") or current_user.get("user_id") or "")
    if not uid:
        raise HTTPException(status_code=403, detail="Missing user identity in token")
    return uid


def build_tenant_context(current_user: dict[str, Any], membership_role: str | None) -> TenantContext:
    """Build trusted tenant identity from validated claims and membership role.

    A tenant id is deliberately mandatory. Falling back to a user id would make
    private mode convenient but would hide missing membership data when the
    application becomes multi-tenant.
    """
    tenant_id = str(current_user.get("tenant_id") or "").strip()
    if not tenant_id or not membership_role:
        raise HTTPException(status_code=403, detail="Tenant context required")
    roles_value = current_user.get("roles", [])
    if isinstance(roles_value, str):
        roles = {role.strip() for role in roles_value.split(",") if role.strip()}
    elif isinstance(roles_value, (list, tuple, set, frozenset)):
        roles = {str(role).strip() for role in roles_value if str(role).strip()}
    else:
        roles = set()
    roles.add(membership_role)
    return TenantContext(tenant_id=tenant_id, subject_id=current_user_id(current_user), roles=frozenset(roles))


async def get_tenant_context(
    current_user: dict[str, Any] = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> TenantContext:
    """Resolve an active tenant membership for a validated access token."""
    from sqlalchemy import select

    from models.product_platform import TenantMembershipModel

    tenant_id = str(current_user.get("tenant_id") or "").strip()
    subject_id = current_user_id(current_user)
    if not tenant_id:
        raise HTTPException(status_code=403, detail="Tenant context required")
    result = await session.execute(
        select(TenantMembershipModel).where(
            TenantMembershipModel.tenant_id == tenant_id,
            TenantMembershipModel.user_id == subject_id,
            TenantMembershipModel.status == "active",
        )
    )
    membership = result.scalar_one_or_none()
    if membership is None:
        raise HTTPException(status_code=403, detail="Active tenant membership required")
    return build_tenant_context(current_user, membership.role)


def get_report_service(
    session: AsyncSession = Depends(get_db_session),
    current_user: dict[str, Any] = Depends(get_current_user),
    context: TenantContext = Depends(get_tenant_context),
) -> Any:
    from services.report_service import ReportService

    return ReportService(
        session=session,
        owner_id=current_user_id(current_user),
        tenant_id=context.tenant_id,
    )


def get_inference_service(
    session: AsyncSession = Depends(get_db_session),
    user: dict[str, Any] = Depends(get_current_user),
    context: TenantContext = Depends(get_tenant_context),
) -> Any:
    from repositories.ml_repository import MlRepository
    from repositories.quote_repository import QuoteRepository
    from services.inference_service import InferenceService

    return InferenceService(
        quote_repo=QuoteRepository(session=session),
        model_repo=MlRepository(
            session=session,
            owner_id=context.subject_id,
            tenant_id=context.tenant_id,
        ),
        owner_id=context.subject_id,
        tenant_id=context.tenant_id,
    )


def get_signal_service(
    session: AsyncSession = Depends(get_db_session),
    current_user: dict[str, Any] = Depends(get_current_user),
    context: TenantContext = Depends(get_tenant_context),
) -> Any:
    from services.signal_service import SignalService

    return SignalService(
        session=session,
        owner_id=current_user_id(current_user),
        tenant_id=context.tenant_id,
    )


def get_backtest_service(
    session: AsyncSession = Depends(get_db_session),
    context: TenantContext = Depends(get_tenant_context),
) -> Any:
    """Build a backtest service from the validated tenant membership."""
    from repositories.backtest_repository import BacktestRepository
    from services.backtest_service import BacktestService

    return BacktestService(
        repository=BacktestRepository(
            session=session,
            owner_id=context.subject_id,
            tenant_id=context.tenant_id,
        ),
        owner_id=context.subject_id,
        tenant_id=context.tenant_id,
    )


async def get_entitlement_snapshot(
    context: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
):
    """Load active plan/add-on state for the trusted tenant context."""
    if settings.private_mode:
        # Private-first mode still has a trusted tenant context, but must not
        # depend on commercial plan/subscription tables. Read only active
        # explicit denies so compliance/incident controls remain effective.
        from sqlalchemy import or_, select

        from models.product_platform import EntitlementGrantModel

        now = datetime.now(UTC).replace(tzinfo=None)
        deny_rows = await session.execute(
            select(EntitlementGrantModel).where(
                EntitlementGrantModel.tenant_id == context.tenant_id,
                or_(EntitlementGrantModel.user_id.is_(None), EntitlementGrantModel.user_id == context.subject_id),
                EntitlementGrantModel.effect == "deny",
                or_(EntitlementGrantModel.starts_at.is_(None), EntitlementGrantModel.starts_at <= now),
                or_(EntitlementGrantModel.ends_at.is_(None), EntitlementGrantModel.ends_at > now),
            )
        )
        denies = [
            {
                "capability": row.capability,
                "effect": row.effect,
                "source": row.source,
                "user_id": row.user_id,
                "starts_at": row.starts_at,
                "ends_at": row.ends_at,
                "quota_limit": row.quota_limit,
            }
            for row in deny_rows.scalars().all()
        ]
        return snapshot_from_records(context.tenant_id, (), denies, ())

    from sqlalchemy import or_, select

    from models.product_platform import (
        EntitlementGrantModel,
        PlanEntitlementModel,
        SubscriptionItemModel,
        SubscriptionModel,
    )

    now = datetime.now(UTC).replace(tzinfo=None)
    plan_rows = await session.execute(
        select(SubscriptionItemModel.plan_id)
        .join(SubscriptionModel, SubscriptionModel.id == SubscriptionItemModel.subscription_id)
        .where(
            SubscriptionModel.tenant_id == context.tenant_id,
            SubscriptionModel.status == "active",
            SubscriptionItemModel.status == "active",
            SubscriptionItemModel.plan_id.is_not(None),
        )
    )
    plan_ids = [plan_id for plan_id in plan_rows.scalars().all() if plan_id]

    quota_rows = await session.execute(
        select(PlanEntitlementModel.capability, PlanEntitlementModel.quota_limit).where(
            PlanEntitlementModel.plan_id.in_(plan_ids or ["__none__"]),
        )
    )
    plan_entitlements = [
        {"capability": capability, "quota_limit": quota_limit}
        for capability, quota_limit in quota_rows.all()
    ]

    grant_rows = await session.execute(
        select(EntitlementGrantModel).where(
            EntitlementGrantModel.tenant_id == context.tenant_id,
            or_(EntitlementGrantModel.user_id.is_(None), EntitlementGrantModel.user_id == context.subject_id),
            or_(EntitlementGrantModel.starts_at.is_(None), EntitlementGrantModel.starts_at <= now),
            or_(EntitlementGrantModel.ends_at.is_(None), EntitlementGrantModel.ends_at > now),
        )
    )
    grants = [
        {
            "capability": row.capability,
            "effect": row.effect,
            "source": row.source,
            "user_id": row.user_id,
            "starts_at": row.starts_at,
            "ends_at": row.ends_at,
            "quota_limit": row.quota_limit,
        }
        for row in grant_rows.scalars().all()
    ]
    return snapshot_from_records(context.tenant_id, plan_ids, grants, plan_entitlements)


def require_capability(capability: Capability) -> Callable[..., Any]:
    """FastAPI dependency enforcing one product capability."""

    async def _check(
        context: TenantContext = Depends(get_tenant_context),
        snapshot: Any = Depends(get_entitlement_snapshot),
    ) -> Any:
        # Always run the pure decision engine first, even in private mode. It
        # validates tenant/snapshot identity and preserves explicit compliance
        # denies; private mode bypasses commercial entitlement only.
        decision = EntitlementService().check(context, snapshot, capability)
        if settings.private_mode:
            if not decision.allowed and decision.reason.startswith("deny:"):
                raise HTTPException(status_code=403, detail=f"Capability denied: {capability.value}")
            return EntitlementDecision(capability, True, "mode:private")
        if not decision.allowed:
            raise HTTPException(status_code=403, detail=f"Capability required: {capability.value}")
        return decision

    _check.__name__ = "require_capability"
    _check.__auth_guard__ = True  # type: ignore[attr-defined]
    return _check


async def consume_quota(
    capability: Capability,
    *,
    request: Request,
    context: TenantContext,
    snapshot: Any,
    amount: int = 1,
) -> Any:
    """Atomically charge a tenant's plan quota before an expensive operation.

    Routes opt in with ``Depends(lambda ...: consume_quota(...))`` or by
    wrapping this function in a small capability-specific dependency. Missing
    Redis is a service-unavailable condition, never permission to bypass a
    paid/free limit.
    """
    from product_platform.usage.redis_store import RedisUsageStore
    from product_platform.usage.store import UsageLimit, UsageLimitExceeded

    if settings.private_mode:
        return None

    maximum = snapshot.quota_for(capability)
    if maximum is None:
        return None
    cache = get_cache()
    client = getattr(cache, "client", None) if cache is not None else None
    if client is None:
        raise HTTPException(status_code=503, detail="Usage service unavailable")

    period = datetime.now(UTC).strftime("%Y-%m")
    operation_id = request.headers.get("Idempotency-Key")
    try:
        return await RedisUsageStore(client).consume(
            UsageLimit(context.tenant_id, capability, period, maximum),
            amount=amount,
            operation_id=operation_id,
        )
    except UsageLimitExceeded as exc:
        raise HTTPException(status_code=429, detail="Usage quota exceeded") from exc


def require_quota(capability: Capability, *, amount: int = 1) -> Callable[..., Any]:
    """Create an opt-in FastAPI dependency for metered capability usage."""

    async def _check_quota(
        request: Request,
        context: TenantContext = Depends(get_tenant_context),
        snapshot: Any = Depends(get_entitlement_snapshot),
    ) -> Any:
        return await consume_quota(
            capability,
            request=request,
            context=context,
            snapshot=snapshot,
            amount=amount,
        )

    _check_quota.__name__ = "require_quota"
    _check_quota.__auth_guard__ = True  # type: ignore[attr-defined]
    return _check_quota


def owned_scope(current_user: dict[str, Any]) -> str | None:
    """Owner filter for a request: ``None`` means "no filter" (admin only)."""
    from core.enums.rbac import has_role

    if has_role(current_user.get("roles", []), "admin"):
        return None
    return current_user_id(current_user)


async def require_user_for_writes(request: Request, authorization: str = Header("")) -> dict[str, Any] | None:
    """Public reference market data is readable anonymously; mutating it is not.

    Applied at mount time to read-only data routers so the unauthenticated
    landing/market pages keep working while POST/PUT/PATCH/DELETE still need a
    real token. Read handlers that are user-scoped must not live on such a router.
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return await get_optional_user(authorization)
    return await get_current_user(authorization)


async def require_role(role: str, current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    """Require user to have at least the specified role.

    Admin always has access to everything.
    """
    from core.enums.rbac import has_role

    user_roles = current_user.get("roles", [])
    if not has_role(user_roles, role):
        raise HTTPException(status_code=403, detail=f"Insufficient permissions: requires {role} or higher")
    return current_user


def require_roles(*roles: str) -> Callable[..., Any]:
    """Dependency factory: require user to have ANY of the listed roles.

    Usage:
        @router.get("/admin-only")
        async def admin_only(user = Depends(require_roles("admin"))):
            ...

        @router.get("/analyst-or-admin")
        async def analyst_or_admin(user = Depends(require_roles("analyst", "admin"))):
            ...
    """
    from core.enums.rbac import has_any_role

    async def _check(current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        user_roles = current_user.get("roles", [])
        if not has_any_role(user_roles, list(roles)):
            raise HTTPException(status_code=403, detail=f"Insufficient permissions: requires one of {list(roles)}")
        return current_user

    # Marker consumed by scripts/auth_policy.py. The closure name ``_check`` is
    # too generic to match safely.
    _check.__auth_guard__ = True  # type: ignore[attr-defined]
    return _check


def get_portfolio_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.portfolio_service import PortfolioService

    return PortfolioService(session=session)


def get_watchlist_service(
    session: AsyncSession = Depends(get_db_session),
    brsapi: Any = Depends(get_brsapi_query_service),
    current_user: dict[str, Any] = Depends(get_current_user),
    context: TenantContext = Depends(get_tenant_context),
) -> Any:
    from services.watchlist_service import WatchlistService

    return WatchlistService(
        session=session,
        brsapi=brsapi,
        user_id=current_user_id(current_user),
        tenant_id=context.tenant_id,
    )


def get_multi_market_signal_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.multi_market_signal_engine import MultiMarketSignalEngine

    return MultiMarketSignalEngine(session=session)


def get_screener_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.screener_service import ScreenerService

    return ScreenerService(session=session)


def get_fake_queue_detector_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.fake_queue_detector import FakeQueueDetector

    return FakeQueueDetector(session=session)


def get_hidden_accumulation_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.hidden_accumulation import HiddenAccumulationDetector

    return HiddenAccumulationDetector(session=session)


def get_signal_performance_tracker_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.signal_performance_tracker import SignalPerformanceTracker

    return SignalPerformanceTracker(session=session)


def get_manipulation_detector_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.manipulation_detector import ManipulationDetector

    return ManipulationDetector(session=session)


def get_real_return_calculator_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.real_return_calculator import RealReturnCalculator

    return RealReturnCalculator(session=session)


def get_iran_fear_greed_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.iran_fear_greed_index import IranFearGreedIndex

    return IranFearGreedIndex(session=session)


def get_historical_level_analyzer_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.historical_level_analyzer import HistoricalLevelAnalyzer

    return HistoricalLevelAnalyzer(session=session)


def get_block_trade_detector_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.block_trade_detector import BlockTradeDetector

    return BlockTradeDetector(session=session)


def get_market_health_index_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.market_health_index import MarketHealthIndex

    return MarketHealthIndex(session=session)


def get_gap_prediction_service(session: AsyncSession = Depends(get_db_session)) -> Any:
    from services.gap_prediction import GapPredictor

    return GapPredictor(session=session)


# ── Gold module (Iranian gold market) ──────────────────────────


def get_gold_live_service(
    brsapi: Any = Depends(get_brsapi_query_service),
) -> Any:
    from services.gold.live_service import GoldLiveService

    return GoldLiveService(brsapi=brsapi)


def get_gold_position_service(
    session: AsyncSession = Depends(get_db_session),
    context: TenantContext = Depends(get_tenant_context),
) -> Any:
    from services.gold.position_service import GoldFuturesPositionService

    return GoldFuturesPositionService(
        session=session,
        owner_id=context.subject_id,
        tenant_id=context.tenant_id,
    )


def get_domestic_gold_provider() -> Any:
    from providers.macro.gold.domestic_gold_provider import DomesticGoldProvider

    return DomesticGoldProvider()


def get_domestic_fx_provider() -> Any:
    from providers.macro.fx.domestic_fx_provider import DomesticFXProvider

    return DomesticFXProvider()


def get_global_gold_provider() -> Any:
    from providers.macro.gold.global_gold_provider import GlobalGoldProvider

    return GlobalGoldProvider()


def get_forex_factory_provider() -> Any:
    from providers.macro_sources.forex_factory import ForexFactoryProvider

    return ForexFactoryProvider()


def get_finnhub_provider() -> Any:
    from providers.macro_sources.finnhub import FinnhubNewsProvider

    return FinnhubNewsProvider()


def get_finnhub_earnings_provider() -> Any:
    from providers.macro_sources.finnhub import FinnhubEarningsProvider

    return FinnhubEarningsProvider()


def get_fmp_provider() -> Any:
    from providers.macro_sources.fmp import FMPProvider

    return FMPProvider()


def get_alpha_vantage_provider() -> Any:
    from providers.macro_sources.alpha_vantage import AlphaVantageNewsProvider

    return AlphaVantageNewsProvider()


def get_gold_news_rss_provider() -> Any:
    from providers.macro_sources.news_rss import GoldNewsRSSProvider

    return GoldNewsRSSProvider()
