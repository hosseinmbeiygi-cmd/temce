"""Strategy-engine API surface (spec §7.2-7.11).

Mounted under ``/api/v1/options/strategy`` (see apps/api/router.py).

- ``POST /templates/{name}``       → one-click strategy from the chain (§7.9)
- ``POST /validate``               → pre-trade validation (§7.10)
- ``POST /adjustments``            → roll/defend/hedge suggestions (§7.6)
- ``POST /signal``                 → composite score (§7.3)
- ``POST /size``                   → fixed-fractional / capped Kelly (§7.4)
- ``POST /dual-payoff``            → expiry payoff + current value (§7.2)
- ``POST /lifecycle/{id}/create``  → PROPOSED (§7.7)
- ``POST /lifecycle/{id}/transition`` → audited state machine (§7.7)
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.dependencies import (
    get_db_session,
    get_tenant_context,
    require_capability,
    require_quota,
)
from domain.options.signals import PositionSizer, SignalGenerator
from domain.options.strategy_engine import (
    AdjustmentEngine,
    ChainQuote,
    GreeksAggregator,
    InMemoryChainLookup,
    StrategyLifecycleTracker,
    StrategyStatus,
    StrategyTemplateLibrary,
    StrategyValidator,
    TemplateLeg,
)
from product_platform.entitlements.catalog import Capability
from product_platform.tenancy.context import TenantContext
from schemas.common.responses import ApiResponse
from services.market_signal_product import (
    DEFAULT_MIN_ACCURACY_SAMPLE,
    DEFAULT_TARGET_ACCURACY,
    evaluate_market_signal,
    load_authoritative_metal_snapshot,
    load_authoritative_option_snapshot,
    load_server_accuracy_evidence,
    record_product_signal_pending,
    sign_snapshot,
    verify_snapshot_signature,
)

router = APIRouter(prefix="/strategy")


# ── Request models ────────────────────────────────────────────────────────


class ChainQuoteIn(BaseModel):
    option_type: str = Field(pattern="^(call|put)$")
    strike: float
    expiry: str
    premium: float
    delta: float = 0.0
    open_interest: int = 0
    bid: float | None = None
    ask: float | None = None


class TemplateRequest(BaseModel):
    spot: float = Field(gt=0)
    quotes: list[ChainQuoteIn]
    params: dict[str, Any] = Field(default_factory=dict)


class ValidateLegIn(BaseModel):
    option_type: str
    action: str = Field(pattern="^(buy|sell)$")
    strike: float | None = None
    premium: float = 0.0
    quantity: float = 1.0
    expiry: str | None = None


class ValidateRequest(BaseModel):
    legs: list[ValidateLegIn]
    quotes: list[ChainQuoteIn] = Field(default_factory=list)
    spot: float = 0.0
    portfolio_state: dict[str, Any] = Field(default_factory=dict)
    user_limits: dict[str, Any] = Field(default_factory=dict)
    estimated_margin: float | None = None


class AdjustmentRequest(BaseModel):
    strategy_state: dict[str, Any]
    market_state: dict[str, Any] = Field(default_factory=dict)


class SignalRequest(BaseModel):
    iv_rank: float = Field(ge=0, le=100)
    skew: float = 0.0
    trend_strength: float = 0.0
    term_structure_slope: float = 0.0
    days_to_expiry: int = 30
    ml_probability: float | None = Field(default=None, ge=0, le=1)
    weights: dict[str, float] | None = None


class ProductSignalRequest(BaseModel):
    """Point-in-time input for the fail-closed options/metal signal product."""

    snapshot: dict[str, Any]
    # HMAC produced by a trusted ingestion worker.  A browser/client cannot
    # turn editable market fields into an actionable signal without it.
    snapshot_signature: str | None = None
    # Kept for request compatibility only.  The endpoint never treats these
    # client-provided counts as evidence; it reads measured outcomes server-side.
    historical_wins: int | None = Field(default=None, ge=0)
    historical_trades: int | None = Field(default=None, ge=0)
    target_accuracy: float = Field(default=0.70, ge=0, le=1)
    minimum_accuracy_sample: int = Field(default=30, ge=1)


class ProductSignalFromMarketRequest(BaseModel):
    """Request a product verdict from a server-owned option/metal snapshot."""

    asset_class: str = Field(default="option", pattern="^(option|gold|silver)$")
    symbol: str = Field(min_length=1, max_length=100)
    target_accuracy: float = Field(default=0.70, ge=0, le=1)
    minimum_accuracy_sample: int = Field(default=30, ge=1)


class SizeRequest(BaseModel):
    capital: float = Field(gt=0)
    max_loss_per_contract: float = Field(gt=0)
    method: str = Field(default="fractional_fixed", pattern="^(fractional_fixed|kelly)$")
    risk_per_trade_pct: float = 1.0
    kelly_cap_pct: float = 25.0
    win_rate: float | None = Field(default=None, ge=0, le=1)
    win_loss_ratio: float | None = Field(default=None, gt=0)


class DualPayoffRequest(BaseModel):
    legs: list[ValidateLegIn]
    spot: float = Field(gt=0)
    days_to_expiry: int = Field(ge=0)
    price_min: float = 0.0
    price_max: float = Field(gt=0)
    step: float = Field(gt=0)
    sigma_by_leg: dict[str, float] = Field(default_factory=dict)
    contract_size: int = Field(default=1000, ge=1)


class TransitionRequest(BaseModel):
    to_status: str


# ── Helpers ───────────────────────────────────────────────────────────────

_LIFECYCLE = StrategyLifecycleTracker()


def _lifecycle_scope(context: TenantContext) -> str:
    """Bind lifecycle state to both the trusted tenant and authenticated user."""
    return f"{context.tenant_id}:{context.subject_id}"


def _chain_from(spot: float, quotes: list[ChainQuoteIn]) -> InMemoryChainLookup:
    return InMemoryChainLookup(
        [
            ChainQuote(
                option_type=q.option_type,
                strike=q.strike,
                expiry=q.expiry,
                premium=q.premium,
                delta=q.delta,
                open_interest=q.open_interest,
                bid=q.bid,
                ask=q.ask,
            )
            for q in quotes
        ],
        spot=spot,
    )


def _legs_from(raw: list[ValidateLegIn]) -> list[TemplateLeg]:
    return [
        TemplateLeg(
            option_type=leg.option_type,
            action=leg.action,
            strike=leg.strike,
            premium=leg.premium,
            quantity=leg.quantity,
            expiry=leg.expiry,
        )
        for leg in raw
    ]


async def _evaluate_product_snapshot(
    session: AsyncSession,
    snapshot: dict[str, Any],
    *,
    snapshot_attested: bool,
    target_accuracy: float,
    minimum_accuracy_sample: int,
) -> dict[str, Any]:
    """Run the common server-owned evidence, gate, and tracking sequence."""
    measured_wins, measured_trades = await load_server_accuracy_evidence(session, snapshot)
    effective_target_accuracy = max(DEFAULT_TARGET_ACCURACY, target_accuracy)
    effective_minimum_sample = max(DEFAULT_MIN_ACCURACY_SAMPLE, minimum_accuracy_sample)
    result = evaluate_market_signal(
        snapshot,
        historical_wins=measured_wins,
        historical_trades=measured_trades,
        target_accuracy=effective_target_accuracy,
        minimum_accuracy_sample=effective_minimum_sample,
        accuracy_source="server_signal_accuracy",
        snapshot_attested=snapshot_attested,
    )
    if result["entry_allowed"]:
        tracking_id = await record_product_signal_pending(session, snapshot, result)
        if tracking_id is None:
            result = {
                **result,
                "signal": "no_entry",
                "entry_allowed": False,
                "blocked_reasons": [
                    *result["blocked_reasons"],
                    "signal_tracking_unavailable",
                ],
                "validation": {
                    **result["validation"],
                    "data_status": "blocked",
                },
            }
        else:
            result = {**result, "signal_id": tracking_id}
    return result


# ── Endpoints ─────────────────────────────────────────────────────────────


@router.get("/templates", summary="Available strategy templates")
async def list_templates() -> ApiResponse[dict[str, Any]]:
    # Templates need a chain; expose names + param hints only.
    lib = StrategyTemplateLibrary(InMemoryChainLookup([], spot=1.0))
    return ApiResponse(success=True, data={"templates": lib.available()})


@router.post("/templates/{name}", summary="Build a strategy with one click (delta-targeted)")
async def build_template(name: str, body: TemplateRequest) -> ApiResponse[dict[str, Any]]:
    try:
        chain = _chain_from(body.spot, body.quotes)
        built = StrategyTemplateLibrary(chain).build(name, **body.params)
    except (ValueError, KeyError) as exc:
        return ApiResponse(success=False, error={"message": str(exc)})
    return ApiResponse(success=True, data=built.as_payload())


@router.post("/validate", summary="Pre-trade validation (liquidity, margin, concentration)")
async def validate(body: ValidateRequest) -> ApiResponse[dict[str, Any]]:
    chain = _chain_from(body.spot, body.quotes) if (body.quotes and body.spot) else None
    errors = StrategyValidator().validate(
        _legs_from(body.legs),
        chain=chain,
        portfolio_state=body.portfolio_state,
        user_limits=body.user_limits,
        estimated_margin=body.estimated_margin,
    )
    return ApiResponse(success=True, data={"errors": errors, "valid": not errors})


@router.post("/adjustments", summary="Roll / defend / delta-hedge suggestions")
async def adjustments(body: AdjustmentRequest) -> ApiResponse[dict[str, Any]]:
    suggestions = AdjustmentEngine().evaluate(body.strategy_state, body.market_state)
    return ApiResponse(success=True, data={"suggestions": suggestions})


@router.post("/signal", summary="Composite signal score (decision support)")
async def signal(body: SignalRequest) -> ApiResponse[dict[str, Any]]:
    generator = SignalGenerator(body.weights)
    result = generator.score(
        {
            "iv_rank": body.iv_rank,
            "skew": body.skew,
            "trend_strength": body.trend_strength,
            "term_structure_slope": body.term_structure_slope,
            "days_to_expiry": body.days_to_expiry,
            "ml_probability": body.ml_probability,
        }
    )
    return ApiResponse(success=True, data=result)


@router.post(
    "/product-signal",
    summary="Fail-closed options/gold/silver signal verdict",
    dependencies=[
        Depends(require_capability(Capability.SIGNALS_BASIC)),
        Depends(require_quota(Capability.SIGNALS_BASIC)),
    ],
)
async def product_signal(
    body: ProductSignalRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ApiResponse[dict[str, Any]]:
    """Return an actionable signal only when data and OOS accuracy gates pass.

    The endpoint accepts a snapshot from a trusted ingestion path and measured
    walk-forward outcomes. It never treats a confidence score or a client-side
    flag as proof of 70% accuracy.
    """
    snapshot_attested = verify_snapshot_signature(body.snapshot, body.snapshot_signature)
    result = await _evaluate_product_snapshot(
        session,
        body.snapshot,
        snapshot_attested=snapshot_attested,
        target_accuracy=body.target_accuracy,
        minimum_accuracy_sample=body.minimum_accuracy_sample,
    )
    return ApiResponse(success=True, data=result)


@router.post(
    "/product-signal/from-market",
    summary="Build an options product verdict from the server market snapshot",
    dependencies=[
        Depends(require_capability(Capability.SIGNALS_BASIC)),
        Depends(require_quota(Capability.SIGNALS_BASIC)),
    ],
)
async def product_signal_from_market(
    body: ProductSignalFromMarketRequest,
    session: AsyncSession = Depends(get_db_session),
) -> ApiResponse[dict[str, Any]]:
    """Load, attest, and evaluate one option/metal without browser prices."""
    asset_class = body.asset_class.strip().lower()
    symbol = body.symbol.strip()
    if asset_class == "option":
        snapshot = await load_authoritative_option_snapshot(session, symbol)
    else:
        snapshot = await load_authoritative_metal_snapshot(session, asset_class, symbol)
    if snapshot is None:
        effective_target = max(DEFAULT_TARGET_ACCURACY, body.target_accuracy)
        return ApiResponse(
            success=True,
            data={
                "product": "market-signal-product",
                "asset_class": asset_class,
                "symbol": symbol,
                "signal": "no_entry",
                "entry_allowed": False,
                "evidence_score": None,
                "trade_plan": None,
                "blocked_reasons": ["authoritative_snapshot_unavailable"],
                "validation": {
                    "accuracy": None,
                    "accuracy_target": effective_target,
                    "accuracy_gate": "invalid",
                    "accuracy_source": "server_signal_accuracy",
                    "snapshot_attested": False,
                    "sample_size": 0,
                    "data_status": "unavailable",
                },
                "disclaimer": "سیگنال تحلیلی است؛ دادهٔ معتبر بازار برای این نماد در دسترس نیست.",
            },
        )

    result = await _evaluate_product_snapshot(
        session,
        snapshot,
        snapshot_attested=True,
        target_accuracy=body.target_accuracy,
        minimum_accuracy_sample=body.minimum_accuracy_sample,
    )
    return ApiResponse(success=True, data=result)


@router.get(
    "/product-signal/option-snapshot/{symbol}",
    summary="Load a server-attested option snapshot",
)
async def option_product_snapshot(
    symbol: str,
    session: AsyncSession = Depends(get_db_session),
) -> ApiResponse[dict[str, Any]]:
    """Return the newest canonical option row and its server signature.

    The route never signs browser-supplied prices.  Missing or malformed
    source data is represented as an unavailable snapshot so callers can show
    ``no_entry`` without falling back to synthetic values.
    """
    snapshot = await load_authoritative_option_snapshot(session, symbol)
    if snapshot is None:
        return ApiResponse(
            success=True,
            data={
                "snapshot": None,
                "snapshot_signature": None,
                "reason": "authoritative_snapshot_unavailable",
            },
        )
    return ApiResponse(
        success=True,
        data={"snapshot": snapshot, "snapshot_signature": sign_snapshot(snapshot)},
    )


@router.post("/size", summary="Position sizing (fixed-fractional / capped Kelly)")
async def size(body: SizeRequest) -> ApiResponse[dict[str, Any]]:
    try:
        sizer = PositionSizer(
            method=body.method,
            risk_per_trade_pct=body.risk_per_trade_pct,
            kelly_cap_pct=body.kelly_cap_pct,
        )
        result = sizer.size(
            capital=body.capital,
            max_loss_per_contract=body.max_loss_per_contract,
            win_rate=body.win_rate,
            win_loss_ratio=body.win_loss_ratio,
        )
    except ValueError as exc:
        return ApiResponse(success=False, error={"message": str(exc)})
    return ApiResponse(success=True, data=result)


@router.post("/dual-payoff", summary="Expiry payoff + current-value curve (Strategy Builder)")
async def dual_payoff(body: DualPayoffRequest) -> ApiResponse[dict[str, Any]]:
    aggregator = GreeksAggregator()
    try:
        curve = aggregator.dual_payoff_curve(
            _legs_from(body.legs),
            spot=body.spot,
            days_to_expiry=body.days_to_expiry,
            price_min=body.price_min,
            price_max=body.price_max,
            step=body.step,
            sigma_by_leg={int(k): v for k, v in body.sigma_by_leg.items()},
            contract_size=body.contract_size,
        )
    except ValueError as exc:
        return ApiResponse(success=False, error={"message": str(exc)})
    return ApiResponse(success=True, data={"curve": curve})


@router.post("/lifecycle/{strategy_id}/create", summary="Register a strategy (PROPOSED)")
async def lifecycle_create(
    strategy_id: str,
    context: TenantContext = Depends(get_tenant_context),
) -> ApiResponse[dict[str, Any]]:
    status = _LIFECYCLE.create(strategy_id, scope_id=_lifecycle_scope(context))
    return ApiResponse(success=True, data={"strategy_id": strategy_id, "status": status.value})


@router.post("/lifecycle/{strategy_id}/transition", summary="Transition strategy status")
async def lifecycle_transition(
    strategy_id: str,
    body: TransitionRequest,
    context: TenantContext = Depends(get_tenant_context),
) -> ApiResponse[dict[str, Any]]:
    try:
        to_status = StrategyStatus(body.to_status)
        status = _LIFECYCLE.transition(strategy_id, to_status, scope_id=_lifecycle_scope(context))
    except (KeyError, ValueError) as exc:
        return ApiResponse(success=False, error={"message": str(exc)})
    return ApiResponse(success=True, data={"strategy_id": strategy_id, "status": status.value})
