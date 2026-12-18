"""Signal Insights & Performance Dashboard API.

Provides endpoints for:
  - Signal accuracy by market/source/symbol
  - Signal backtesting against historical data
  - Walk-forward validation results
  - Ensemble optimization status
  - Confidence scoring breakdowns
  - Risk-adjusted filter results
  - Auto-retrain pipeline triggers
  - Multi-timeframe confirmation
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query

from apps.api.dependencies import get_db_session, get_tenant_context, require_capability, require_quota, require_roles
from apps.api.error_handlers import safe_error_detail, safe_error_message
from core.config import settings
from core.logging import get_logger
from core.time import utc_now_naive
from jobs.cancellation import request_cancel
from jobs.queue_publisher import get_job_queue_publisher
from models.job_run import JobRunModel
from product_platform.entitlements.catalog import Capability
from product_platform.tenancy.context import TenantContext
from schemas.common.responses import ApiResponse

logger = get_logger(__name__)
router = APIRouter()


async def _enqueue_signal_insight_job(
    job_name: str,
    params: dict[str, Any],
    context: TenantContext,
) -> dict[str, Any]:
    """Queue a heavy signal-insights operation and return its poll identity."""
    publisher = get_job_queue_publisher()
    job_id = await publisher.publish(
        job_name,
        params={**params, "_owner_id": context.subject_id, "_tenant_id": context.tenant_id},
    )
    if not job_id:
        raise HTTPException(status_code=503, detail="Background worker queue unavailable")
    return {
        "status": "queued",
        "job_id": job_id,
        "poll_path": f"/api/v1/signal-insights/jobs/{job_id}",
        "cancel_path": f"/api/v1/signal-insights/jobs/{job_id}/cancel",
    }


@router.get("/accuracy", summary="Signal accuracy by market",
            description="Get signal accuracy metrics grouped by market and source")
async def get_signal_accuracy(
    market: str = Query("all", description="stock / gold / currency / crypto / option / commodity / ime / all"),
    days: int = Query(30, ge=1, le=365),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
) -> ApiResponse[dict[str, Any]]:
    try:
        from services.signal_accuracy_tracker import SignalAccuracyTracker

        tracker = SignalAccuracyTracker()
        market_filter = None if market == "all" else market
        result = await tracker.get_accuracy_by_market(
            market=market_filter, days=days, page=page, page_size=page_size
        )

        if not result.success or result.value is None:
            return ApiResponse(success=False, data=None, error={"message": safe_error_detail(result.error, default_message="Unknown error")})

        accuracy_page = result.value
        return ApiResponse(
            success=True,
            data={
                "items": accuracy_page.items,
                "total": accuracy_page.total,
                "page": accuracy_page.page,
                "page_size": accuracy_page.page_size,
                "total_pages": accuracy_page.total_pages,
                "filters": {"market": market, "days": days},
                "generated_at": utc_now_naive().isoformat(),
            },
        )
    except Exception as e:
        logger.exception("Signal accuracy endpoint failed")
        return ApiResponse(success=False, data=None, error={"message": safe_error_message(e)})


@router.get("/accuracy/symbol/{symbol}", summary="Signal accuracy by symbol",
            description="Get detailed accuracy metrics for a specific symbol")
async def get_symbol_accuracy(
    symbol: str = Path(..., min_length=1, max_length=20),
    days: int = Query(90, ge=1, le=365),
) -> ApiResponse[dict[str, Any]]:
    try:
        from services.signal_accuracy_tracker import SignalAccuracyTracker

        tracker = SignalAccuracyTracker()
        result = await tracker.get_accuracy_by_symbol(symbol=symbol, days=days)

        if not result.success:
            return ApiResponse(success=False, data=None, error={"message": safe_error_detail(result.error, default_message="Unknown error")})

        return ApiResponse(success=True, data=result.value)
    except Exception as e:
        logger.exception("Symbol accuracy endpoint failed")
        return ApiResponse(success=False, data=None, error={"message": safe_error_message(e)})


@router.post(
    "/backtest",
    summary="Backtest signals",
    description="Run backtest on generated signals against historical price data",
    dependencies=[
        Depends(require_capability(Capability.BACKTEST_BASIC)),
        Depends(require_quota(Capability.BACKTEST_BASIC)),
    ],
)
async def backtest_signals(
    market: str = Query("all", description="Market filter: stock / gold / etc."),
    source: str = Query("all", description="Source filter: rule_based / ml_ensemble / etc."),
    days_forward: int = Query(30, ge=5, le=90),
    limit: int = Query(100, ge=1, le=500),
    context: TenantContext = Depends(get_tenant_context),
) -> ApiResponse[dict[str, Any]]:
    try:
        params = {
            "market": market,
            "source": source,
            "days_forward": days_forward,
            "limit": limit,
        }
        # Private-first keeps the existing local workflow.  Once commercial
        # mode is enabled, heavy work is never run inside the API process.
        if not settings.private_mode:
            data = await _enqueue_signal_insight_job("SignalInsightsBacktestJob", params, context)
            return ApiResponse(success=True, data=data)

        from services.signal_insights_execution import run_signal_backtest

        data = await run_signal_backtest(params)
        return ApiResponse(success=True, data=data)
    except Exception as e:
        logger.exception("Backtest endpoint failed")
        return ApiResponse(success=False, data=None, error={"message": safe_error_message(e)})


@router.get(
    "/walk-forward",
    summary="Walk-forward validation",
    description="Run walk-forward validation for ML models on a market",
    dependencies=[
        Depends(require_capability(Capability.BACKTEST_BASIC)),
        Depends(require_quota(Capability.BACKTEST_BASIC)),
    ],
)
async def get_walk_forward(
    market: str = Query("stock", description="Market to validate"),
    model_name: str = Query("xgboost", description="ML model name"),
    num_windows: int = Query(5, ge=2, le=20),
    context: TenantContext = Depends(get_tenant_context),
) -> ApiResponse[dict[str, Any]]:
    try:
        params = {"market": market, "model_name": model_name, "num_windows": num_windows}
        if not settings.private_mode:
            data = await _enqueue_signal_insight_job("SignalInsightsWalkForwardJob", params, context)
            return ApiResponse(success=True, data=data)

        from services.signal_insights_execution import run_signal_walk_forward

        return ApiResponse(success=True, data=await run_signal_walk_forward(params))

    except Exception as e:
        logger.exception("Walk-forward endpoint failed")
        return ApiResponse(success=False, data=None, error={"message": safe_error_message(e)})


@router.get("/jobs/{job_id}", summary="Get signal-insights job status")
async def get_signal_insights_job(
    job_id: str = Path(..., min_length=1, max_length=50),
    session: Any = Depends(get_db_session),
    context: TenantContext = Depends(get_tenant_context),
) -> ApiResponse[dict[str, Any]]:
    from sqlalchemy import select

    row = (
        await session.execute(
            select(JobRunModel).where(
                JobRunModel.id == job_id,
                JobRunModel.owner_id == context.subject_id,
                JobRunModel.tenant_id == context.tenant_id,
                JobRunModel.job_type.in_(("SignalInsightsBacktestJob", "SignalInsightsWalkForwardJob")),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Signal-insights job not found")
    import json

    try:
        result = json.loads(row.result or "{}")
    except (TypeError, ValueError):
        result = {}
    return ApiResponse(
        success=True,
        data={
            "job_id": row.id,
            "job_type": row.job_type,
            "status": row.status or "unknown",
            "progress_pct": row.progress_pct,
            "result": result,
            "error": row.error_message,
        },
    )


@router.post("/jobs/{job_id}/cancel", summary="Cancel signal-insights job")
async def cancel_signal_insights_job(
    job_id: str = Path(..., min_length=1, max_length=50),
    session: Any = Depends(get_db_session),
    context: TenantContext = Depends(get_tenant_context),
) -> ApiResponse[dict[str, Any]]:
    from sqlalchemy import select

    row = (
        await session.execute(
            select(JobRunModel).where(
                JobRunModel.id == job_id,
                JobRunModel.owner_id == context.subject_id,
                JobRunModel.tenant_id == context.tenant_id,
                JobRunModel.job_type.in_(("SignalInsightsBacktestJob", "SignalInsightsWalkForwardJob")),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Signal-insights job not found")
    if row.status not in ("pending", "running"):
        return ApiResponse(success=True, data={"job_id": job_id, "status": row.status, "cancelled": False})
    if not await request_cancel(job_id):
        raise HTTPException(status_code=503, detail="Cancellation store unavailable")
    return ApiResponse(success=True, data={"job_id": job_id, "status": "cancellation_requested", "cancelled": True})


@router.get("/ensemble", summary="Ensemble optimization",
            description="Get optimal ensemble configuration for each market")
async def get_ensemble_optimization(
    market: str = Query("all", description="Market to optimize or 'all'"),
) -> ApiResponse[dict[str, Any]]:
    try:
        from services.ensemble_optimizer import EnsembleOptimizer

        optimizer = EnsembleOptimizer()

        if market == "all":
            all_result = await optimizer.optimize_all_markets()
            if not all_result.success or all_result.value is None:
                return ApiResponse(success=False, data=None, error={"message": safe_error_detail(all_result.error, default_message="Optimization failed")})
            return ApiResponse(
                success=True,
                data={
                    "markets": {
                        m: e.to_dict() for m, e in all_result.value.items()
                    },
                    "generated_at": utc_now_naive().isoformat(),
                },
            )
        else:
            single_result = await optimizer.optimize(market)
            if not single_result.success or single_result.value is None:
                return ApiResponse(success=False, data=None, error={"message": safe_error_detail(single_result.error, default_message="Optimization failed")})
            return ApiResponse(
                success=True,
                data={
                    **single_result.value.to_dict(),
                    "generated_at": utc_now_naive().isoformat(),
                },
            )
    except Exception as e:
        logger.exception("Ensemble optimization endpoint failed")
        return ApiResponse(success=False, data=None, error={"message": safe_error_message(e)})


@router.get("/confidence", summary="Confidence scoring breakdown",
            description="Get confidence score breakdown for a signal")
async def get_confidence_scoring(
    symbol: str = Query(..., description="Symbol to score"),
    market: str = Query("stock", description="Market type"),
    direction: str = Query("buy", description="Signal direction"),
    source: str = Query("rule_based", description="Signal source"),
    signal_strength: float = Query(0.5, ge=0.0, le=1.0),
) -> ApiResponse[dict[str, Any]]:
    try:
        from services.confidence_scorer import ConfidenceScorer

        scorer = ConfidenceScorer()
        result = await scorer.compute_confidence(
            symbol=symbol,
            market=market,
            direction=direction,
            source=source,
            signal_strength=signal_strength,
        )

        return ApiResponse(
            success=True,
            data={
                **result.to_dict(),
                "symbol": symbol,
                "market": market,
                "direction": direction,
                "generated_at": utc_now_naive().isoformat(),
            },
        )
    except Exception as e:
        logger.exception("Confidence scoring endpoint failed")
        return ApiResponse(success=False, data=None, error={"message": safe_error_message(e)})


@router.post(
    "/retrain",
    summary="Trigger model retrain",
    description="Trigger auto-retrain for a market or all markets",
    dependencies=[Depends(require_roles("admin"))],
)
async def trigger_retrain(
    market: str = Query("all", description="Market to retrain or 'all'"),
    force: bool = Query(False, description="Force retrain regardless of accuracy"),
) -> ApiResponse[dict[str, Any]]:
    try:
        from services.auto_retrain_pipeline import AutoRetrainPipeline

        pipeline = AutoRetrainPipeline()

        if market == "all":
            all_result = await pipeline.retrain_all_markets(force=force)
            if not all_result.success or all_result.value is None:
                return ApiResponse(success=False, data=None, error={"message": safe_error_detail(all_result.error, default_message="Retrain failed")})
            reports = all_result.value
            return ApiResponse(
                success=True,
                data={
                    "reports": [r.to_dict() for r in reports],
                    "total_retrained": len([m for r in reports for m in r.models_retrained]),
                    "generated_at": utc_now_naive().isoformat(),
                },
            )
        else:
            single_result = await pipeline.check_and_retrain(market=market, force=force)
            if not single_result.success or single_result.value is None:
                return ApiResponse(success=False, data=None, error={"message": safe_error_detail(single_result.error, default_message="Retrain failed")})
            return ApiResponse(
                success=True,
                data={
                    **single_result.value.to_dict(),
                    "generated_at": utc_now_naive().isoformat(),
                },
            )
    except Exception as e:
        logger.exception("Retrain endpoint failed")
        return ApiResponse(success=False, data=None, error={"message": safe_error_message(e)})


@router.get("/multi-timeframe", summary="Multi-timeframe confirmation",
            description="Confirm a signal across multiple timeframes")
async def get_multi_timeframe_confirmation(
    symbol: str = Query(..., description="Symbol to confirm"),
    market: str = Query("stock", description="Market type"),
    direction: str = Query("buy", description="Primary signal direction"),
    timeframe: str = Query("daily", description="Primary timeframe"),
) -> ApiResponse[dict[str, Any]]:
    try:
        from services.multi_timeframe_confirmer import MultiTimeframeConfirmer

        confirmer = MultiTimeframeConfirmer()
        result = await confirmer.confirm_signal(
            symbol=symbol,
            market=market,
            primary_direction=direction,
            primary_timeframe=timeframe,
        )

        return ApiResponse(
            success=True,
            data={
                **result.to_dict(),
                "generated_at": utc_now_naive().isoformat(),
            },
        )
    except Exception as e:
        logger.exception("Multi-timeframe endpoint failed")
        return ApiResponse(success=False, data=None, error={"message": safe_error_message(e)})


@router.get("/risk-filter", summary="Risk-adjusted signal filter",
            description="Apply risk filter to check if a signal passes risk thresholds")
async def get_risk_filter(
    symbol: str = Query(..., description="Symbol to check"),
    market: str = Query("stock", description="Market type"),
    direction: str = Query("buy", description="Signal direction"),
    score: float = Query(50.0, ge=0, le=100),
    confidence: float = Query(0.5, ge=0.0, le=1.0),
    risk_tolerance: str = Query("moderate", description="conservative / moderate / aggressive"),
) -> ApiResponse[dict[str, Any]]:
    try:
        from services.risk_adjusted_filter import RiskAdjustedFilter

        signal = {
            "symbol": symbol,
            "market": market,
            "direction": direction,
            "score": score,
            "confidence": confidence,
        }

        risk_filter = RiskAdjustedFilter()
        result = await risk_filter.filter_signal(
            signal=signal,
            risk_tolerance=risk_tolerance,
        )

        return ApiResponse(
            success=True,
            data={
                **result.to_dict(),
                "generated_at": utc_now_naive().isoformat(),
            },
        )
    except Exception as e:
        logger.exception("Risk filter endpoint failed")
        return ApiResponse(success=False, data=None, error={"message": safe_error_message(e)})
