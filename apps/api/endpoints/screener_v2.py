"""Smart Screener V2 API — Enhanced endpoints with advanced analytics."""

from __future__ import annotations

import hashlib
import json
import math
import time
from contextlib import aclosing
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, field_validator

from apps.api.error_handlers import safe_error_message
from core.config import settings
from core.currency import rial_to_toman_float
from core.logging import get_logger
from core.rate_limit import get_rate_limiter
from schemas.common.responses import ApiResponse

logger = get_logger(__name__)

router = APIRouter()

# ── Cache ──
_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL = 60
_UNIVERSE_LIMIT = 200


def _cache_get(key: str) -> Any | None:
    if key in _CACHE:
        ts, val = _CACHE[key]
        if time.time() - ts < _CACHE_TTL:
            return val
        del _CACHE[key]
    return None


def _cache_set(key: str, val: Any) -> None:
    _CACHE[key] = (time.time(), val)
    if len(_CACHE) > 50:
        oldest = min(_CACHE, key=lambda k: _CACHE[k][0])
        del _CACHE[oldest]


# ── Rate Limiting ──
# Uses the shared core RateLimiter instead of a duplicated in-memory window.
# Limits are configurable via Settings so ops can tune without a deploy.
_RATE_LIMIT_WINDOW = settings.screener_v2_rate_window_seconds
_RATE_LIMIT_MAX = settings.screener_v2_rate_max
_screener_limiter = get_rate_limiter()


def _check_rate_limit(client_ip: str) -> bool:
    key = f"screener-v2:{client_ip}"
    if not _screener_limiter.has_limit(key):
        _screener_limiter.set_limit(
            key,
            rate=_RATE_LIMIT_MAX / _RATE_LIMIT_WINDOW,
            burst=_RATE_LIMIT_MAX,
            window_seconds=_RATE_LIMIT_WINDOW,
        )
    return _screener_limiter.allow(key)


# ── Valid sort columns ──
VALID_SORT_COLUMNS = {
    "composite_score",
    "smc_score",
    "technical_score",
    "momentum_score",
    "risk_score",
    "change_pct",
    "volume",
    "value",
    "liquidity_score",
    "power_score",
    "structure_score",
    "orderflow_score",
    "trigger_score",
    "rsi",
    "macd_histogram",
    "adx",
    "bb_pct",
    "atr_pct",
    "pe_ratio",
    "eps",
    "market_value",
    "last_price",
    "trend_strength",
    "pattern_confidence",
}


def _validate_sort_by(sort_by: str) -> str:
    if sort_by not in VALID_SORT_COLUMNS:
        return "composite_score"
    return sort_by


def _validate_sort_order(sort_order: str) -> str:
    """Whitelist sort direction. Anything invalid falls back to desc."""
    return "asc" if isinstance(sort_order, str) and sort_order.lower() == "asc" else "desc"


def _finite_json(value: Any) -> Any:
    """Preserve real zeroes and serialize unavailable numeric readings as null."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Decimal) and not value.is_finite():
        return None
    if isinstance(value, dict):
        return {key: _finite_json(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_finite_json(item) for item in value]
    return value


def _toman(value: Any) -> float | None:
    try:
        return _finite_json(rial_to_toman_float(_finite_json(value), default=None))
    except (TypeError, ValueError, ArithmeticError):
        return None


def _n(value: float | None, digits: int) -> float | None:
    """Round a measured value; pass an unmeasured one through as ``null``.

    ``round(None, 2)`` used to be impossible here because absence arrived as 0.0, which the
    client then drew as a real reading — RSI 0 is maximum oversold and %B 0 is a close on the
    lower band. Null is the only honest rendering of "no candles to compute on".
    """
    value = _finite_json(value)
    return None if value is None else round(value, digits)


def _item(r: Any) -> dict[str, Any]:
    """One screener row as the API returns it. Shared by GET and POST so the two never drift."""
    return _finite_json({
        "symbol": r.symbol,
        "name": r.name,
        "market": r.market,
        "industry": r.industry,
        "last_price": r.last_price,
        # User-facing unit. The raw fields above stay rial for existing consumers.
        "last_price_toman": _toman(r.last_price),
        "change_pct": r.change_pct,
        "volume": r.volume,
        "value": r.value,
        "value_toman": _toman(r.value),
        "currency": "TMN",
        "smc_score": _n(r.smc_score, 4),
        "phase": r.phase,
        "rank": r.rank,
        "reason": r.reason,
        "liquidity_score": _n(r.liquidity_score, 4),
        "power_score": _n(r.power_score, 4),
        "structure_score": _n(r.structure_score, 4),
        "orderflow_score": _n(r.orderflow_score, 4),
        "trigger_score": _n(r.trigger_score, 4),
        "analyticsComputed": r.analytics_computed,
        "analyticsBars": r.analytics_bars,
        "rsi": _n(r.rsi, 2),
        "macd_histogram": _n(r.macd_histogram, 4),
        "bb_pct": _n(r.bb_pct, 4),
        "atr_pct": _n(r.atr_pct, 2),
        "adx": _n(r.adx, 2),
        "trend_direction": r.trend_direction,
        "trend_strength": _n(r.trend_strength, 4),
        "volatility_regime": r.volatility_regime,
        "pattern_signal": r.pattern_signal,
        "pattern_confidence": _n(r.pattern_confidence, 4),
        "technical_score": _n(r.technical_score, 4),
        "momentum_score": _n(r.momentum_score, 4),
        "risk_score": _n(r.risk_score, 4),
        "composite_score": _n(r.composite_score, 4),
        "composite_signal": r.composite_signal,
        "support_level": r.support_level,
        "resistance_level": r.resistance_level,
        "distance_to_support": r.distance_to_support,
        "distance_to_resistance": r.distance_to_resistance,
        "poc_price": r.poc_price,
        "value_area_high": r.value_area_high,
        "value_area_low": r.value_area_low,
        "volume_trend": r.volume_trend,
        "pe_ratio": r.pe_ratio,
        "eps": r.eps,
        "market_value": r.market_value,
        "market_value_toman": _toman(r.market_value),
    })


async def _fetch_v2_market_data(
    limit: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Fetch BrsApi snapshots and daily history and convert them to screener inputs.

    Uses the shared ``services.market_watch_helper`` helpers so that V2 endpoints do not
    duplicate the snapshot fetching / conversion logic already used by the main screener.

    The history map is what makes the advanced analytics real: without it every symbol was
    analysed with an empty series, so the engine's "not computed" defaults were exported as
    RSI 0.00 and ADX 0.00 for the entire market.
    """
    from brsapi.services.query_service import BrsApiQueryService
    from core.database import get_session
    from services.market_watch_helper import fetch_history_map, fetch_market_watch

    # ``get_session()`` is an async generator; ``aclosing`` guarantees the DB
    # session is closed deterministically even though we return from inside
    # the loop (relying on GC finalisation leaks the connection under load).
    async with aclosing(get_session()) as sessions:
        async for sess in sessions:
            svc = BrsApiQueryService(session=sess)
            instruments, market_watch = await fetch_market_watch(svc, limit=limit)
            symbols: set[str] = {str(i["symbol"]) for i in instruments if i.get("symbol")}
            history_map: dict[str, list[dict[str, Any]]] = {}
            try:
                history_map = await fetch_history_map(svc, symbols=symbols)
            except Exception as exc:  # pragma: no cover - depends on the history table
                # Missing history is reported per symbol as "not measured", never filled in.
                logger.warning("Screener V2 daily history unavailable: %s", exc)
            return instruments, market_watch, history_map

    return [], [], {}


# ── Schemas ──


class ScreenerV2Request(BaseModel):
    """Request body for V2 screener filter."""

    filters: list[dict[str, Any]] = Field(default_factory=list, max_length=25)
    logic: Literal["and", "or"] = "and"
    sort_by: str = Field("composite_score", max_length=64)
    sort_order: str = Field("desc", max_length=8)
    limit: int = Field(50, ge=1, le=200)
    page: int = Field(1, ge=1)
    page_size: int | None = Field(None, ge=1, le=200)
    market: str | None = Field(None, max_length=40)
    min_score: float = Field(0.0, ge=-1.0, le=1.0)
    include_details: bool = Field(True)
    timeframe: Literal["daily", "weekly", "monthly"] = "daily"
    risk_tolerance: Literal["low", "medium", "high"] = "medium"
    signal_filter: Literal["strong_buy", "buy", "neutral", "sell", "strong_sell"] | None = None

    @field_validator("filters")
    @classmethod
    def validate_criteria(cls, criteria: list[dict[str, Any]]) -> list[dict[str, Any]]:
        valid_fields = VALID_SORT_COLUMNS | {
            "symbol", "name", "market", "industry", "phase", "composite_signal", "trend_direction",
            "volatility_regime", "volume_trend", "pattern_signal", "distance_to_support", "distance_to_resistance",
        }
        validated = []
        for item in criteria:
            field = item.get("field")
            op = item.get("operator", "gte")
            value = item.get("value")
            if not isinstance(field, str) or field not in valid_fields:
                raise ValueError("Unsupported screener filter field")
            if not isinstance(op, str) or op not in {
                "gte", "lte", "gt", "lt", "eq", "neq", "between", "contains", "in", "not_in"
            }:
                raise ValueError("Unsupported screener filter operator")
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                raise ValueError("Screener filter requires a numeric or text value")
            if isinstance(value, str) and (not value.strip() or len(value) > 256):
                raise ValueError("Screener filter requires a short, non-empty value")
            condition = {"field": field, "operator": op, "value": value}
            if op == "between":
                upper = item.get("value_to")
                if isinstance(upper, bool) or not isinstance(upper, (int, float, str)):
                    raise ValueError("Screener filter requires an upper bound")
                if isinstance(upper, str) and len(upper) > 256:
                    raise ValueError("Screener filter requires a short upper bound")
                condition["value_to"] = upper
            validated.append(condition)
            if op in {"gte", "lte", "gt", "lt", "between"}:
                try:
                    low = float(value)
                    high = float(item["value_to"]) if op == "between" else low
                    if not math.isfinite(low) or not math.isfinite(high) or high < low:
                        raise ValueError
                except (KeyError, ValueError, TypeError, OverflowError) as exc:
                    raise ValueError("Screener filter requires finite, ordered bounds") from exc
            else:
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    continue
                except OverflowError as exc:
                    raise ValueError("Screener filter requires a finite value") from exc
                if not math.isfinite(number):
                    raise ValueError("Screener filter requires a finite value")
        return validated


def _paged_data(
    results: list[Any],
    stats: dict[str, Any],
    *,
    page: int,
    size: int,
    scanned: int,
    include_details: bool = True,
) -> dict[str, Any]:
    total = len(results)
    start = (page - 1) * size
    items = [_item(row) for row in results[start:start + size]]
    if not include_details:
        for item in items:
            for field in ("support_level", "resistance_level", "distance_to_support", "distance_to_resistance",
                          "poc_price", "value_area_high", "value_area_low"):
                item.pop(field, None)
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": size,
        "total_pages": (total + size - 1) // size,
        "stats": _finite_json(stats),
        "universe": {"scope": "bounded_snapshot_sample", "scanned": scanned, "limit": _UNIVERSE_LIMIT},
    }


# ── Endpoints ──


@router.get(
    "",
    summary="Smart Screener V2",
    description="Enhanced screener with advanced analytics, pattern recognition, and multi-timeframe analysis.",
)
async def screener_v2(
    request: Request,
    sort_by: str = Query("composite_score", description="Sort column"),
    sort_order: str = Query("desc", description="asc or desc"),
    limit: int = Query(50, ge=1, le=200),
    min_score: float = Query(0.0, ge=-1.0, le=1.0, description="Minimum composite score"),
    market: str | None = Query(None, description="Market filter"),
    page: int | None = Query(None, ge=1),
    page_size: int | None = Query(None, ge=1, le=200),
) -> ApiResponse[dict[str, Any]]:
    """Run enhanced screener with advanced analytics."""
    # Rate limiting
    client_ip = getattr(request, "client", None)
    ip = client_ip.host if client_ip else "unknown"
    if not _check_rate_limit(ip):
        return ApiResponse(success=False, data={"items": [], "total": 0}, error={"message": "Rate limit exceeded"})

    sort_by = _validate_sort_by(sort_by)
    sort_order = _validate_sort_order(sort_order)

    cache_key = hashlib.md5(
        f"v2:{sort_by}:{sort_order}:{limit}:{min_score}:{market}:{page}:{page_size}".encode(),
        usedforsecurity=False,
    ).hexdigest()
    cached = _cache_get(cache_key)
    if cached:
        return ApiResponse(success=True, data=cached)

    try:
        instruments, market_watch, history_map = await _fetch_v2_market_data(limit=_UNIVERSE_LIMIT)

        if not instruments:
            return ApiResponse(
                success=False, data={"items": [], "total": 0}, error={"message": "No market data available"}
            )

        from services.smart_screener_v2 import SmartScreenerV2

        screener = SmartScreenerV2()
        results, stats = screener.batch_analyze(
            instruments=instruments,
            market_watch=market_watch,
            history_map=history_map,
            sort_by=sort_by,
            sort_order=sort_order,
            limit=len(instruments),
            min_score=min_score,
            market=market,
        )

        data = _paged_data(results, stats, page=page or 1, size=page_size or limit, scanned=len(instruments))
        _cache_set(cache_key, data)
        return ApiResponse(success=True, data=data)

    except Exception as exc:
        logger.exception("Screener V2 failed: %s", exc)
        return ApiResponse(success=False, data={"items": [], "total": 0}, error={"message": safe_error_message(exc)})


@router.post(
    "/filter",
    summary="Smart Screener V2 Filter",
    description="Enhanced filter with advanced criteria and analytics.",
)
async def screener_v2_filter(
    request: Request,
    body: ScreenerV2Request,
) -> ApiResponse[dict[str, Any]]:
    """Run enhanced screener with advanced filters."""
    client_ip = getattr(request, "client", None)
    ip = client_ip.host if client_ip else "unknown"
    if not _check_rate_limit(ip):
        return ApiResponse(success=False, data={"items": [], "total": 0}, error={"message": "Rate limit exceeded"})

    body.sort_by = _validate_sort_by(body.sort_by)
    body.sort_order = _validate_sort_order(body.sort_order)

    cache_key = hashlib.md5(
        ("v2f:" + json.dumps(body.model_dump(mode="json"), sort_keys=True, allow_nan=False)).encode(),
        usedforsecurity=False,
    ).hexdigest()
    cached = _cache_get(cache_key)
    if cached:
        return ApiResponse(success=True, data=cached)

    try:
        instruments, market_watch, history_map = await _fetch_v2_market_data(limit=_UNIVERSE_LIMIT)

        if not instruments:
            return ApiResponse(
                success=False, data={"items": [], "total": 0}, error={"message": "No market data available"}
            )

        from services.smart_screener_v2 import _RISK_CONFIGS, ScreenerConfig, SmartScreenerV2

        risk_overrides = _RISK_CONFIGS.get(body.risk_tolerance, _RISK_CONFIGS["medium"])
        config = ScreenerConfig(
            timeframe=body.timeframe,
            smart_money_weight=risk_overrides["smart_money_weight"],
            technical_weight=risk_overrides["technical_weight"],
            fundamental_weight=risk_overrides["fundamental_weight"],
            momentum_weight=risk_overrides["momentum_weight"],
            risk_multiplier=risk_overrides["risk_multiplier"],
        )
        screener = SmartScreenerV2(config=config)

        results, stats = screener.batch_analyze(
            instruments=instruments,
            market_watch=market_watch,
            history_map=history_map,
            sort_by=body.sort_by,
            sort_order=body.sort_order,
            limit=len(instruments),  # paginate only after all filters
            min_score=body.min_score,
            market=body.market,
            filters=body.filters,
            filter_logic=body.logic,
        )

        if body.signal_filter:
            results = [r for r in results if r.composite_signal == body.signal_filter]
            stats = screener._compute_stats(results, results)

        data = _paged_data(
            results, stats, page=body.page, size=body.page_size or body.limit,
            scanned=len(instruments), include_details=body.include_details,
        )
        data["applied_filters"] = body.filters
        data["signal_filter"] = body.signal_filter
        _cache_set(cache_key, data)
        return ApiResponse(success=True, data=data)

    except Exception as exc:
        logger.exception("Screener V2 filter failed: %s", exc)
        return ApiResponse(success=False, data={"items": [], "total": 0}, error={"message": safe_error_message(exc)})


@router.get(
    "/compare",
    summary="Compare Symbols",
    description="Compare multiple symbols side by side with advanced analytics.",
)
async def compare_symbols(
    request: Request,
    symbols: str = Query(..., max_length=640, description="Comma-separated symbol list"),
) -> ApiResponse[dict[str, Any]]:
    """Compare multiple symbols with detailed analytics."""
    client_ip = getattr(request, "client", None)
    ip = client_ip.host if client_ip else "unknown"
    if not _check_rate_limit(ip):
        return ApiResponse(success=False, data={"items": []}, error={"message": "Rate limit exceeded"})

    symbol_list = list(dict.fromkeys(s.strip() for s in symbols.split(",") if s.strip()))
    if len(symbol_list) < 2 or len(symbol_list) > 10:
        return ApiResponse(success=False, data={"items": []}, error={"message": "Provide 2-10 symbols"})

    try:
        from brsapi.services.query_service import BrsApiQueryService
        from core.database import get_session

        async with aclosing(get_session()) as _sessions:
            async for sess in _sessions:
                svc = BrsApiQueryService(session=sess)
                snapshots = await svc.get_enriched_snapshots(limit=500)
                snap_map = {s.get("symbol"): s for s in snapshots if s.get("symbol") in symbol_list}

                from services.market_watch_helper import DAILY_HISTORY_DAYS, candles_from_daily_rows
                from services.smart_screener_v2 import SmartScreenerV2

                screener = SmartScreenerV2()

                results = []
                for sym in symbol_list:
                    s = snap_map.get(sym)
                    if not s:
                        continue
                    quote = {
                        "symbol": sym,
                        "price_close": s.get("price_close", 0),
                        "price_last": s.get("price_last", 0),
                        "price_change_pct": s.get("price_last_change_pct", 0),
                        "volume": s.get("trade_volume", 0),
                        "value": s.get("trade_value", 0),
                        "pe_ratio": s.get("pe_ratio"),
                        "eps": s.get("eps"),
                        "market_value": s.get("market_value"),
                    }
                    # Real candles per symbol. This endpoint used to pass an empty history, so
                    # every comparison it rendered was built from uncomputed indicators.
                    ins_code = str(s["ins_id"]) if s.get("ins_id") else None
                    rows = await svc.get_historical_daily(sym, ins_id=ins_code, limit=DAILY_HISTORY_DAYS) if ins_code else []
                    # The shared history query includes a symbol fallback, which
                    # can mix securities after a symbol is reused or renamed.
                    history = candles_from_daily_rows([row for row in rows if str(row.get("ins_id")) == ins_code])
                    result = screener.analyze_symbol(
                        sym, s.get("name", sym), s.get("market", ""), s.get("sector", ""), quote, history
                    )
                    item = _item(result)
                    item["ins_code"] = ins_code
                    item["snapshot_fetched_at"] = s.get("fetched_at")
                    results.append(item)

                data = {
                    "items": results,
                    "unavailable_symbols": [sym for sym in symbol_list if sym not in snap_map],
                    "snapshot_sample_limit": 500,
                }
                if not results:
                    return ApiResponse(success=False, data=data, error={"message": "No requested symbols in the snapshot sample"})
                return ApiResponse(success=True, data=data)

    except Exception as exc:
        logger.exception("Compare symbols failed: %s", exc)
        return ApiResponse(success=False, data={"items": []}, error={"message": safe_error_message(exc)})

    return ApiResponse(
        success=False,
        data={"items": []},
        error={"message": "No database session available"},
    )


def _source_number(raw: Any) -> float | None:
    try:
        value = float(raw)
    except (ValueError, TypeError, OverflowError):
        return None
    return value if math.isfinite(value) else None


@router.get(
    "/sectors",
    summary="Sector Analysis",
    description="Analyze sector rotation and relative strength.",
)
async def sector_analysis(
    request: Request,
) -> ApiResponse[dict[str, Any]]:
    """Get sector rotation analysis."""
    client_ip = getattr(request, "client", None)
    ip = client_ip.host if client_ip else "unknown"
    if not _check_rate_limit(ip):
        return ApiResponse(success=False, data={"sectors": []}, error={"message": "Rate limit exceeded"})

    cache_key = "sectors:analysis"
    cached = _cache_get(cache_key)
    if cached:
        return ApiResponse(success=True, data=cached)

    try:
        from brsapi.services.query_service import BrsApiQueryService
        from core.database import get_session

        async with aclosing(get_session()) as _sessions:
            async for sess in _sessions:
                svc = BrsApiQueryService(session=sess)
                snapshots = await svc.get_enriched_snapshots(limit=500)

                sector_data: dict[str, dict] = {}
                for s in snapshots:
                    sector = s.get("sector") or "نامشخص"
                    values = sector_data.setdefault(sector, {"symbols": 0, "change": [], "volume": [], "market_value": []})
                    values["symbols"] += 1
                    for source_key, output_key in (
                        ("price_last_change_pct", "change"), ("trade_volume", "volume"), ("market_value", "market_value")
                    ):
                        measured = _source_number(s.get(source_key))
                        if measured is not None:
                            values[output_key].append(measured)

                sectors = []
                for name, values in sector_data.items():
                    changes = values["change"]
                    avg_change = _finite_json(sum(changes) / len(changes)) if changes else None
                    breadth = sum(change > 0 for change in changes) / len(changes) if changes else None
                    signal = "not_measured"
                    if avg_change is not None and breadth is not None:
                        signal = (
                            "strong_buy" if avg_change > 3 and breadth > 0.7
                            else "buy" if avg_change > 1 and breadth > 0.55
                            else "sell" if avg_change < -3 and breadth < 0.3
                            else "neutral"
                        )
                    sectors.append({
                        "sector": name,
                        "symbol_count": values["symbols"],
                        "change_measured_count": len(changes),
                        "volume_measured_count": len(values["volume"]),
                        "market_value_measured_count": len(values["market_value"]),
                        "avg_change_pct": round(avg_change, 2) if avg_change is not None else None,
                        "total_volume": _finite_json(sum(values["volume"])) if values["volume"] else None,
                        "breadth": round(breadth, 4) if breadth is not None else None,
                        "total_market_value": _finite_json(sum(values["market_value"])) if values["market_value"] else None,
                        "signal": signal,
                    })

                sectors.sort(key=lambda x: (x["avg_change_pct"] is not None, x["avg_change_pct"] or 0), reverse=True)
                data = {
                    "sectors": sectors, "total_sectors": len(sectors),
                    "universe": {"scope": "bounded_snapshot_sample", "scanned": len(snapshots), "limit": 500},
                }
                _cache_set(cache_key, data)
                return ApiResponse(success=True, data=data)

    except Exception as exc:
        logger.exception("Sector analysis failed: %s", exc)
        return ApiResponse(success=False, data={"sectors": []}, error={"message": safe_error_message(exc)})

    return ApiResponse(
        success=False,
        data={"sectors": []},
        error={"message": "No database session available"},
    )
