"""Shared execution functions for signal-insights API and worker jobs."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import core.database as database
from services.signal_lifecycle import is_definitive_signal

CancelCheck = Callable[[], Awaitable[bool]]


class SignalInsightsCancelled(Exception):
    """Raised when an operator requested cooperative cancellation."""


async def _check_cancel(cancel_check: CancelCheck | None) -> None:
    if cancel_check is not None and await cancel_check():
        raise SignalInsightsCancelled()


async def _load_backtest_snapshots(
    market: str, source: str, limit: int, days_forward: int,
) -> list[dict[str, Any]]:
    """Use only previously recorded, confirmed public/system signal snapshots."""
    from sqlalchemy import text

    if database.async_session_factory is None:
        raise RuntimeError("Database not available")
    # At most one daily bar exists per calendar day; recent snapshots cannot
    # possibly complete this horizon. The evaluator still checks bar counts.
    latest_possible = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=days_forward)
    async with database.async_session_factory() as session:
        rows = (await session.execute(text("""
            SELECT p.id, p.symbol, p.market, p.source, p.direction,
                   p.timeframe, GREATEST(p.generated_at, p.created_at), p.full_signal
            FROM public.paper_signal_snapshots AS p
            WHERE p.user_id IS NULL
              AND (to_jsonb(p)->>'tenant_id') IS NULL
              AND p.generated_at < :latest_possible
              AND p.created_at < :latest_possible
              AND p.direction = 'buy'
              AND p.full_signal ->> 'bar_confirmed' = 'true'
              AND p.full_signal ->> 'execution_status' = 'tradable'
              AND (:market = 'all' OR p.market = :market)
              AND (:source = 'all' OR p.source = :source)
            ORDER BY GREATEST(p.generated_at, p.created_at) DESC, p.id
            LIMIT :limit
        """), {"market": market, "source": source, "limit": limit,
               "latest_possible": latest_possible})).fetchall()

    signals = []
    for sid, symbol, kind, origin, direction, timeframe, recorded, raw in rows:
        if not isinstance(raw, dict):
            continue
        bar_confirmed = raw.get("bar_confirmed")
        if not isinstance(bar_confirmed, bool):
            continue
        if not is_definitive_signal(direction, bar_confirmed, raw.get("bar_close_at")):
            continue
        if raw.get("execution_status") != "tradable" or not isinstance(recorded, datetime):
            continue
        close_at = datetime.fromisoformat(raw["bar_close_at"].replace("Z", "+00:00"))
        known_at = recorded.replace(tzinfo=UTC) if recorded.tzinfo is None else recorded.astimezone(UTC)
        if close_at > known_at:
            continue
        signal = {**raw, "id": sid, "symbol": symbol, "market": kind, "source": origin,
                  "direction": direction, "timeframe": timeframe, "generated_at": known_at}
        signals.append(signal)
    return signals


async def run_signal_backtest(
    params: dict[str, Any],
    *,
    cancel_check: CancelCheck | None = None,
) -> dict[str, Any]:
    from services.signal_backtest_engine import BacktestResult, SignalBacktestEngine

    await _check_cancel(cancel_check)
    market = str(params.get("market", "all"))
    source = str(params.get("source", "all"))
    days_forward = int(params.get("days_forward", 30))
    limit = int(params.get("limit", 100))
    if not 1 <= days_forward <= 252 or not 1 <= limit <= 500:
        raise ValueError("Invalid signal backtest horizon or limit")
    signals = await _load_backtest_snapshots(market, source, limit, days_forward)
    await _check_cancel(cancel_check)
    if signals:
        backtester = SignalBacktestEngine()
        result = await backtester.backtest_signals(
            signals=signals,
            days_forward=days_forward,
            market=None if market == "all" else market,
            source=None if source == "all" else source,
            cancel_check=cancel_check,
        )
    else:
        return {
            **BacktestResult().to_dict(),
            "signals_generated": 0,
            "signals_selected": 0,
            "signals_tested": 0,
            "signals_not_evaluated": 0,
            "sample_source": "recorded_public_confirmed_signal_snapshots",
            "note": "No previously recorded, confirmed public signals were available for the requested backtest.",
            "filters": {"market": market, "source": source, "days_forward": days_forward},
        }
    await _check_cancel(cancel_check)
    if not result.success or result.value is None:
        raise RuntimeError(result.error or "Backtest failed")
    tested = result.value.total_signals
    response = {
        **result.value.to_dict(),
        "signals_generated": 0,
        "signals_selected": len(signals),
        "sample_source": "recorded_public_confirmed_signal_snapshots",
        "signals_tested": tested,
        "signals_not_evaluated": len(signals) - tested,
        "filters": {"market": market, "source": source, "days_forward": days_forward},
        "generated_at": datetime.now(UTC).isoformat(),
    }
    if tested == 0:
        response["note"] = "No recorded signals were evaluable against the available later price data and filters."
    return response


async def run_signal_walk_forward(
    params: dict[str, Any],
    *,
    cancel_check: CancelCheck | None = None,
) -> dict[str, Any]:
    from sqlalchemy import text

    from services.signal_feature_pipeline import SignalFeaturePipeline
    from services.walk_forward_validator import WalkForwardValidator

    if database.async_session_factory is None:
        raise RuntimeError("Database not available")

    market = str(params.get("market", "stock"))
    model_name = str(params.get("model_name", "xgboost"))
    num_windows = int(params.get("num_windows", 5))
    table_map = {
        "stock": "brsapi_historical_daily",
        "gold": "brsapi_gold_coin_history",
        "currency": "brsapi_currency_history",
        "crypto": "brsapi_gold_currency_pro_daily_history",
    }
    table = table_map.get(market, "brsapi_historical_daily")

    async with database.async_session_factory() as session:
        await _check_cancel(cancel_check)
        row = (
            await session.execute(
                text(
                    f"""
                    SELECT symbol FROM {table}
                    WHERE price_close > 0 AND trade_volume > 0
                    GROUP BY symbol
                    ORDER BY SUM(trade_volume) DESC LIMIT 1
                    """
                )
            )
        ).fetchone()
        if not row:
            raise RuntimeError("No data available")
        symbol = row[0]
        hist = (
            await session.execute(
                text(
                    f"""
                    SELECT price_close, trade_volume, price_max, price_min
                    FROM {table}
                    WHERE symbol = :symbol AND price_close > 0
                    ORDER BY date DESC LIMIT 500
                    """
                ),
                {"symbol": symbol},
            )
        ).fetchall()

    closes = [float(item[0]) for item in reversed(hist)]
    volumes = [float(item[1] or 0) for item in reversed(hist)]
    highs = [float(item[2] or 0) for item in reversed(hist)]
    lows = [float(item[3] or 0) for item in reversed(hist)]
    if len(closes) < 100:
        raise RuntimeError("Not enough historical data")

    pipeline = SignalFeaturePipeline()
    all_features = []
    for i in range(50, len(closes)):
        await _check_cancel(cancel_check)
        price_data = {
            "closes": closes[:i],
            "volumes": volumes[:i],
            "highs": highs[:i],
            "lows": lows[:i],
            "values": [v * c for v, c in zip(volumes[:i], closes[:i], strict=False)],
            "last_price": closes[i - 1],
        }
        all_features.append(
            await pipeline.extract(symbol=symbol, market=market, price_data=price_data)
        )
    if len(all_features) < 50:
        raise RuntimeError("Not enough feature samples")

    validator = WalkForwardValidator()
    result = await validator.validate_model(
        market=market,
        model_name=model_name,
        feature_sequence=all_features,
        closes=closes,
        num_windows=num_windows,
        cancel_check=cancel_check,
    )
    await _check_cancel(cancel_check)
    if not result.success or result.value is None:
        raise RuntimeError(result.error or "Validation failed")
    return {
        **result.value.to_dict(),
        "symbol": symbol,
        "generated_at": datetime.now(UTC).isoformat(),
    }

