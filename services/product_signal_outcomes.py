"""Point-in-time outcome evaluation for product-generated signals.

This path is deliberately separate from the general signal orchestrator. Product
signals are allowed to contribute to the server-owned accuracy evidence only after
their prediction horizon has elapsed and an authoritative historical price exists.
Missing option history is an unavailable outcome, never a guessed price.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from core.database import text
from core.logging import get_logger

logger = get_logger(__name__)

OPTION_PRODUCT_SOURCE = "options-product-v1"
GOLD_PRODUCT_SOURCE = "gold-product-v1"
SILVER_PRODUCT_SOURCE = "silver-product-v1"
PRODUCT_INTRADAY_HORIZON_DAYS = 1


def _horizon_days(timeframe: str | None) -> int:
    return {
        "daily": 2,
        "1d": 2,
        "2day": 3,
        "3day": 5,
        "weekly": 8,
        "1w": 8,
        "monthly": 23,
        "1m": 23,
        "quarterly": 65,
        "3m": 65,
        "intraday": PRODUCT_INTRADAY_HORIZON_DAYS,
    }.get((timeframe or "daily").lower(), 5)


def _as_positive_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


async def _load_option_history(
    session: Any,
    *,
    symbol: str,
    start_date: date,
    due_date: date,
) -> tuple[float, float | None, float | None] | None:
    """Return exit/high/low from canonical normalized option history.

    The contract join is intentional: a symbol must resolve to an actual option
    contract and the price must come from ``option_snapshots``. Raw market snapshots
    are not a substitute for a historical option-contract time series.
    """
    result = await session.execute(text("""
        SELECT
            MAX(os.high_price),
            MIN(os.low_price),
            (
                SELECT COALESCE(
                    NULLIF(os2.settlement_price, 0),
                    NULLIF(os2.close_price, 0),
                    NULLIF(os2.last_price, 0)
                )
                FROM option_snapshots os2
                JOIN option_contracts oc2 ON oc2.id = os2.contract_id
                WHERE oc2.symbol = :symbol
                  AND os2.date >= :due_date
                  AND COALESCE(os2.settlement_price, os2.close_price, os2.last_price) > 0
                ORDER BY os2.date ASC
                LIMIT 1
            ) AS exit_price
        FROM option_snapshots os
        JOIN option_contracts oc ON oc.id = os.contract_id
        WHERE oc.symbol = :symbol
          AND os.date BETWEEN :start_date AND :due_date
          AND COALESCE(os.close_price, os.last_price) > 0
    """), {"symbol": symbol, "start_date": start_date, "due_date": due_date})
    row = result.fetchone()
    if not row:
        return None
    exit_price = _as_positive_float(row[2])
    if exit_price is None:
        return None
    high_price = _as_positive_float(row[0])
    low_price = _as_positive_float(row[1])
    return exit_price, high_price, low_price


async def _load_metal_history(
    session: Any,
    *,
    symbol: str,
    start_epoch: int,
    due_epoch: int,
) -> tuple[float, float | None, float | None] | None:
    """Return point-in-time metal prices from provider epoch snapshots."""
    result = await session.execute(text("""
        WITH provider_prices AS (
            SELECT price, time_unix
            FROM brsapi_gold_currency_pro_prices
            WHERE section = 'gold' AND symbol = :symbol AND time_unix IS NOT NULL
            UNION ALL
            SELECT price, time_unix
            FROM brsapi_commodity_prices
            WHERE category = 'precious_metal' AND symbol = :symbol AND time_unix IS NOT NULL
            UNION ALL
            SELECT price, time_unix
            FROM brsapi_gold_coin_prices
            WHERE symbol = :symbol AND time_unix IS NOT NULL
        )
        SELECT
            MAX(price) FILTER (WHERE time_unix BETWEEN :start_epoch AND :due_epoch),
            MIN(price) FILTER (WHERE time_unix BETWEEN :start_epoch AND :due_epoch),
            (
                SELECT price
                FROM provider_prices
                WHERE time_unix >= :due_epoch AND price > 0
                ORDER BY time_unix ASC
                LIMIT 1
            ) AS exit_price
        FROM provider_prices
        WHERE time_unix BETWEEN :start_epoch AND :due_epoch
          AND price > 0
    """), {
        "symbol": symbol,
        "start_epoch": start_epoch,
        "due_epoch": due_epoch,
    })
    row = result.fetchone()
    if not row:
        return None
    exit_price = _as_positive_float(row[2])
    if exit_price is None:
        return None
    return exit_price, _as_positive_float(row[0]), _as_positive_float(row[1])


async def evaluate_pending_product_signals(*, batch_size: int = 100) -> dict[str, int]:
    """Evaluate due option/metal product signals against provider history."""
    from core.database import async_session_factory
    from services.signal_accuracy_tracker import SignalAccuracyTracker

    empty = {"evaluated": 0, "unavailable": 0, "errors": 0}
    if async_session_factory is None:
        return empty

    now = datetime.now(UTC).replace(tzinfo=None)
    try:
        async with async_session_factory() as session:
            pending_result = await session.execute(text("""
                SELECT sa.id, sa.signal_id, sa.symbol, sa.market,
                       sa.source, sa.direction, sa.timeframe,
                       sa.signal_price, sa.signal_strength, sa.signal_confidence,
                       sa.ml_score, sa.rule_score, sa.generated_at,
                       sa.target1_price, sa.target2_price, sa.stop_loss_price
                FROM signal_accuracy sa
                WHERE sa.outcome_set_at IS NULL
                  AND (
                      (sa.source = :option_source AND sa.market = 'option')
                      OR (
                          sa.source IN (:gold_source, :silver_source)
                          AND sa.market IN ('gold', 'silver')
                      )
                  )
                  AND sa.direction IN ('buy', 'sell')
                  AND sa.generated_at IS NOT NULL
                  AND sa.generated_at <= (
                      :now - (
                          CASE sa.timeframe
                              WHEN 'daily' THEN INTERVAL '2 days'
                              WHEN '1d' THEN INTERVAL '2 days'
                              WHEN '2day' THEN INTERVAL '3 days'
                              WHEN '3day' THEN INTERVAL '5 days'
                              WHEN 'weekly' THEN INTERVAL '8 days'
                              WHEN '1w' THEN INTERVAL '8 days'
                              WHEN 'monthly' THEN INTERVAL '23 days'
                              WHEN '1m' THEN INTERVAL '23 days'
                              WHEN 'quarterly' THEN INTERVAL '65 days'
                              WHEN '3m' THEN INTERVAL '65 days'
                              WHEN 'intraday' THEN INTERVAL '1 day'
                              ELSE INTERVAL '5 days'
                          END
                      )
                  )
                ORDER BY sa.generated_at ASC
                LIMIT :batch_size
            """), {
                "option_source": OPTION_PRODUCT_SOURCE,
                "gold_source": GOLD_PRODUCT_SOURCE,
                "silver_source": SILVER_PRODUCT_SOURCE,
                "now": now,
                "batch_size": batch_size,
            })
            rows = pending_result.fetchall()
            if not rows:
                return empty

            tracker = SignalAccuracyTracker()
            result_counts = dict(empty)
            for row in rows:
                try:
                    signal_id = row[1]
                    symbol = row[2]
                    market = row[3]
                    source = row[4]
                    direction = row[5]
                    timeframe = row[6] or "daily"
                    signal_price = _as_positive_float(row[7])
                    generated_at = row[12]
                    if not signal_id or not symbol or signal_price is None or not isinstance(generated_at, datetime):
                        result_counts["errors"] += 1
                        continue

                    horizon_days = _horizon_days(timeframe)
                    due_at = generated_at + timedelta(days=horizon_days)
                    if market == "option":
                        history = await _load_option_history(
                            session,
                            symbol=symbol,
                            start_date=generated_at.date(),
                            due_date=due_at.date(),
                        )
                    elif market in {"gold", "silver"} and source in {
                        GOLD_PRODUCT_SOURCE,
                        SILVER_PRODUCT_SOURCE,
                    }:
                        history = await _load_metal_history(
                            session,
                            symbol=symbol,
                            start_epoch=int(generated_at.replace(tzinfo=UTC).timestamp()),
                            due_epoch=int(due_at.replace(tzinfo=UTC).timestamp()),
                        )
                    else:
                        history = None
                    if history is None:
                        result_counts["unavailable"] += 1
                        continue
                    exit_price, high_price, low_price = history

                    stored_target1 = _as_positive_float(row[13])
                    stored_target2 = _as_positive_float(row[14])
                    stored_stop = _as_positive_float(row[15])
                    target1 = stored_target1 or (signal_price * 1.05 if direction == "buy" else signal_price * 0.95)
                    target2 = stored_target2 or (signal_price * 1.10 if direction == "buy" else signal_price * 0.90)
                    stop_loss = stored_stop or (signal_price * 0.97 if direction == "buy" else signal_price * 1.03)
                    outcome = await tracker.evaluate_signal(
                        signal={
                            "id": signal_id,
                            "symbol": symbol,
                            "market": market,
                            "source": source,
                            "direction": direction,
                            "timeframe": timeframe,
                            "price": signal_price,
                            "strength": float(row[8] or 0),
                            "confidence": float(row[9] or 0),
                            "ml_score": row[10],
                            "rule_score": row[11],
                            "generated_at": generated_at,
                        },
                        entry_price=signal_price,
                        exit_price=exit_price,
                        high_price=high_price,
                        low_price=low_price,
                        target1=target1,
                        target2=target2,
                        stop_loss=stop_loss,
                    )
                    await session.execute(text("""
                        UPDATE signal_accuracy
                        SET actual_return_pct = :actual_return_pct,
                            direction_correct = :direction_correct,
                            max_profit_pct = :max_profit_pct,
                            max_loss_pct = :max_loss_pct,
                            hit_target1 = :hit_target1,
                            hit_target2 = :hit_target2,
                            stopped_out = :stopped_out,
                            entry_price = :entry_price,
                            exit_price = :exit_price,
                            outcome_set_at = :outcome_set_at
                        WHERE id = :id
                          AND outcome_set_at IS NULL
                    """), {
                        "id": row[0],
                        "actual_return_pct": outcome.actual_return_pct,
                        "direction_correct": outcome.direction_correct,
                        "max_profit_pct": outcome.max_profit_pct,
                        "max_loss_pct": outcome.max_loss_pct,
                        "hit_target1": outcome.hit_target1,
                        "hit_target2": outcome.hit_target2,
                        "stopped_out": outcome.stopped_out,
                        "entry_price": signal_price,
                        "exit_price": exit_price,
                        "outcome_set_at": datetime.now(UTC).replace(tzinfo=None),
                    })
                    result_counts["evaluated"] += 1
                except Exception:  # noqa: BLE001 - isolate one bad signal from the batch
                    result_counts["errors"] += 1
                    logger.exception("Product signal outcome evaluation failed")

            if result_counts["evaluated"]:
                await session.commit()
            return result_counts
    except Exception:
        logger.exception("Product signal outcome job failed")
        return {"evaluated": 0, "unavailable": 0, "errors": 1}


__all__ = [
    "GOLD_PRODUCT_SOURCE",
    "OPTION_PRODUCT_SOURCE",
    "PRODUCT_INTRADAY_HORIZON_DAYS",
    "SILVER_PRODUCT_SOURCE",
    "evaluate_pending_product_signals",
]
