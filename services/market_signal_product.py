"""Fail-closed signal product contract for options, gold, and silver.

This module deliberately separates three concepts that are often confused in
trading UIs: data readiness, a directional rule score, and measured historical
accuracy.  A displayed score is never presented as proven accuracy.  An
actionable entry is returned only after all gates pass, including an
out-of-sample accuracy sample supplied by the caller.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import math
from datetime import UTC, date, datetime
from typing import Any

from core.database import select, text
from core.logging import get_logger
from core.time import today_tehran
from core.time.market_dates import parse_market_date

SUPPORTED_ASSETS = {"option", "gold", "silver"}
DEFAULT_TARGET_ACCURACY = 0.70
DEFAULT_MIN_ACCURACY_SAMPLE = 30
DEFAULT_MAX_SNAPSHOT_AGE_MINUTES = 15
OPTION_SNAPSHOT_QUERY_TIMEOUT_SECONDS = 3.0
SERVER_ACCURACY_QUERY_TIMEOUT_SECONDS = 3.0
MIN_RISK_REWARD = 1.5
MIN_DIRECTIONAL_EDGE = 0.25
METAL_STOP_LOSS_FRACTION = 0.02
METAL_TARGET_PROFIT_FRACTION = 0.04
# Versioned product-policy inputs. These are not accuracy evidence; they define
# the executable plan used after the server has observed a directional edge.
OPTION_TREND_NORMALIZATION_PERCENT = 3.0
OPTION_STOP_LOSS_FRACTION = 0.25
OPTION_TARGET_PROFIT_FRACTION = 0.50

logger = get_logger(__name__)

_ACCURACY_MARKET_BY_ASSET = {
    "option": "option",
    "gold": "gold",
    "silver": "silver",
}

# ``snapshot.source`` identifies the market-data provenance.  It is not the
# producer of the directional signal and must never select the accuracy rows;
# otherwise raw-feed names such as ``brsapi_option_snapshots`` get mixed with
# strategy outcomes.  These server-owned identifiers are also the values a
# trusted producer must persist in ``signal_accuracy.source``.
_PRODUCT_SIGNAL_SOURCE_BY_ASSET = {
    "option": "options-product-v1",
    "gold": "gold-product-v1",
    "silver": "silver-product-v1",
}


def _snapshot_bytes(snapshot: dict[str, Any]) -> bytes:
    """Return the canonical bytes signed by the server-side ingestion path."""
    return json.dumps(
        snapshot,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")


def _snapshot_signing_key(secret_key: str | None = None) -> bytes:
    if secret_key is None:
        from core.config import settings

        secret_key = settings.secret_key
    return str(secret_key).encode("utf-8")


def sign_snapshot(snapshot: dict[str, Any], *, secret_key: str | None = None) -> str:
    """Sign a canonical market snapshot for trusted internal producers.

    The browser must not manufacture this value.  Ingestion workers can use
    this helper after they have read and validated a provider/database row.
    """
    return hmac.new(
        _snapshot_signing_key(secret_key), _snapshot_bytes(snapshot), hashlib.sha256
    ).hexdigest()


def verify_snapshot_signature(
    snapshot: dict[str, Any], signature: str | None, *, secret_key: str | None = None
) -> bool:
    if not isinstance(signature, str) or not signature.strip():
        return False
    expected = sign_snapshot(snapshot, secret_key=secret_key)
    return hmac.compare_digest(expected, signature.strip())


async def load_authoritative_option_snapshot(
    session: Any, symbol: str
) -> dict[str, Any] | None:
    """Build a product snapshot from the canonical BrsApi option table.

    This is a server-side feature builder, not a browser strategy input. It
    derives IV from the signed quote, the as-of ``akhzar_ytm`` macro row, and
    explicit product-policy levels. Missing or non-finite inputs remain absent
    so the downstream gate blocks instead of accepting browser estimates.
    """
    normalized_symbol = str(symbol).strip()
    if not normalized_symbol:
        return None

    try:
        async with asyncio.timeout(OPTION_SNAPSHOT_QUERY_TIMEOUT_SECONDS):
            result = await session.execute(
                text(
                    """
                    SELECT o.id, o.symbol, o.option_type, o.strike_price, o.price_last,
                           underlying_price_last, underlying_price_last_change_pct,
                           date_end, bid_price_1, ask_price_1, trade_volume,
                           open_interest, fetched_at,
                           macro.akhzar_ytm
                    FROM brsapi_option_snapshots o
                    LEFT JOIN LATERAL (
                        SELECT akhzar_ytm
                        FROM market_macro_indicators
                        WHERE indicator_date <= (o.fetched_at AT TIME ZONE 'Asia/Tehran')::date
                        ORDER BY indicator_date DESC
                        LIMIT 1
                    ) macro ON TRUE
                    WHERE o.symbol = :symbol
                    ORDER BY o.fetched_at DESC NULLS LAST, o.id DESC
                    LIMIT 1
                    """
                ),
                {"symbol": normalized_symbol},
            )
        row = result.mappings().first()
    except Exception as exc:  # noqa: BLE001 - unavailable source must fail closed
        logger.warning("Authoritative option snapshot unavailable: %s", exc)
        return None

    if not row:
        return None
    observed_at = _parse_timestamp(row.get("fetched_at"))
    if observed_at is None:
        return None

    trend_pct = _as_float(row.get("underlying_price_last_change_pct"))
    underlying_trend = (
        None
        if trend_pct is None
        else max(-1.0, min(1.0, trend_pct / OPTION_TREND_NORMALIZATION_PERCENT))
    )

    bid = _as_float(row.get("bid_price_1"))
    ask = _as_float(row.get("ask_price_1"))
    open_interest = _as_float(row.get("open_interest"))
    volume = _as_float(row.get("trade_volume"))
    liquidity_score = 0.0
    if (
        bid is not None
        and ask is not None
        and bid > 0
        and ask >= bid
        and open_interest is not None
        and volume is not None
        and open_interest >= 10
        and volume >= 5
    ):
        midpoint = (bid + ask) / 2.0
        spread_pct = ((ask - bid) / midpoint * 100.0) if midpoint > 0 else math.inf
        if spread_pct <= 10.0:
            liquidity_score = 1.0

    option_type = str(row.get("option_type") or "").lower()
    trend_strength = underlying_trend
    if option_type == "put" and trend_strength is not None:
        trend_strength = -trend_strength
    strike = _as_float(row.get("strike_price"))
    underlying_price = _as_float(row.get("underlying_price_last"))
    expiry = row.get("date_end")
    expiry_date = _parse_expiry(expiry if isinstance(expiry, str) else str(expiry or ""))
    expiry_value = expiry_date.isoformat() if expiry_date is not None else None
    risk_free_rate = _as_float(row.get("akhzar_ytm"))
    risk_free_source = "market_macro_indicators.akhzar_ytm" if risk_free_rate is not None else None
    mid = (bid + ask) / 2.0 if bid is not None and ask is not None and ask >= bid else None
    implied_volatility: float | None = None
    if (
        mid is not None
        and underlying_price is not None
        and strike is not None
        and expiry_date is not None
        and risk_free_rate is not None
        and 0 <= risk_free_rate <= 1
    ):
        days_to_expiry = (expiry_date - today_tehran()).days
        if days_to_expiry > 0:
            from domain.options.pricing import implied_volatility as solve_implied_volatility

            implied_volatility = solve_implied_volatility(
                mid,
                underlying_price,
                strike,
                days_to_expiry / 365.0,
                risk_free_rate,
                option_type,
            )

    entry_price: float | None = None
    stop_loss_price: float | None = None
    target1_price: float | None = None
    risk_reward: float | None = None
    if mid is not None and trend_strength is not None:
        if trend_strength >= MIN_DIRECTIONAL_EDGE and ask is not None:
            entry_price = ask
            stop_loss_price = entry_price * (1.0 - OPTION_STOP_LOSS_FRACTION)
            target1_price = entry_price * (1.0 + OPTION_TARGET_PROFIT_FRACTION)
        elif trend_strength <= -MIN_DIRECTIONAL_EDGE and bid is not None:
            entry_price = bid
            stop_loss_price = entry_price * (1.0 + OPTION_STOP_LOSS_FRACTION)
            target1_price = entry_price * (1.0 - OPTION_TARGET_PROFIT_FRACTION)
        if entry_price and stop_loss_price and target1_price:
            risk_reward = round(
                abs(target1_price - entry_price) / abs(entry_price - stop_loss_price),
                4,
            )

    return {
        "snapshot_id": str(row.get("id") or ""),
        "asset_class": "option",
        "symbol": str(row.get("symbol") or normalized_symbol),
        "source": "brsapi_option_snapshots",
        "timeframe": "intraday",
        "observed_at": observed_at.isoformat(),
        "status": "confirmed",
        "last_price": _as_float(row.get("price_last")),
        "trend_strength": trend_strength,
        "risk_reward": risk_reward,
        "liquidity_score": liquidity_score,
        "option_type": option_type,
        "strike": strike,
        "underlying_price": underlying_price,
        "expiry": expiry_value,
        "bid": bid,
        "ask": ask,
        "implied_volatility": implied_volatility,
        "risk_free_rate": risk_free_rate,
        "risk_free_source": risk_free_source,
        "entry_price": entry_price,
        "stop_loss_price": stop_loss_price,
        "target1_price": target1_price,
    }


async def load_authoritative_metal_snapshot(
    session: Any, asset_class: str, symbol: str
) -> dict[str, Any] | None:
    """Build a server-owned gold/silver snapshot from persisted provider data.

    The provider tables do not expose a local bid/ask book for these instruments,
    so this function deliberately leaves ``liquidity_score`` unavailable.  The
    product gate then reports ``no_entry`` instead of inventing execution
    liquidity.  The price, change, timestamp, and policy trade levels remain
    available for the UI and for an operator to understand the block.
    """
    normalized_asset = str(asset_class).strip().lower()
    normalized_symbol = str(symbol).strip()
    if normalized_asset not in {"gold", "silver"} or not normalized_symbol:
        return None

    try:
        async with asyncio.timeout(OPTION_SNAPSHOT_QUERY_TIMEOUT_SECONDS):
            result = await session.execute(
                text(
                    """
                    SELECT id, symbol, price, change_percent, unit, date, time,
                           time_unix, fetched_at, source
                    FROM (
                        SELECT id, symbol, price, change_percent, unit, date, time,
                               time_unix, fetched_at,
                               'brsapi_gold_currency_pro_prices' AS source
                        FROM brsapi_gold_currency_pro_prices
                        WHERE section = 'gold' AND symbol = :symbol
                        UNION ALL
                        SELECT id, symbol, price, change_percent, unit, date, time,
                               time_unix, fetched_at,
                               'brsapi_commodity_prices' AS source
                        FROM brsapi_commodity_prices
                        WHERE category = 'precious_metal' AND symbol = :symbol
                        UNION ALL
                        SELECT id, symbol, price, change_percent, unit, date, time,
                               time_unix, fetched_at,
                               'brsapi_gold_coin_prices' AS source
                        FROM brsapi_gold_coin_prices
                        WHERE symbol = :symbol
                    ) provider_prices
                    ORDER BY time_unix DESC NULLS LAST,
                             fetched_at DESC NULLS LAST,
                             id DESC
                    LIMIT 1
                    """
                ),
                {"symbol": normalized_symbol},
            )
        row = result.mappings().first()
    except Exception as exc:  # noqa: BLE001 - unavailable provider data fails closed
        logger.warning("Authoritative metal snapshot unavailable: %s", exc)
        return None

    if not row:
        return None

    observed_at = _parse_observed_at(row)
    price = _as_float(row.get("price"))
    change_percent = _as_float(row.get("change_percent"))
    if observed_at is None or price is None or price <= 0 or change_percent is None:
        return None

    trend_strength = max(-1.0, min(1.0, change_percent / OPTION_TREND_NORMALIZATION_PERCENT))
    entry_price: float | None = None
    stop_loss_price: float | None = None
    target1_price: float | None = None
    if trend_strength >= MIN_DIRECTIONAL_EDGE:
        entry_price = price
        stop_loss_price = price * (1.0 - METAL_STOP_LOSS_FRACTION)
        target1_price = price * (1.0 + METAL_TARGET_PROFIT_FRACTION)
    elif trend_strength <= -MIN_DIRECTIONAL_EDGE:
        entry_price = price
        stop_loss_price = price * (1.0 + METAL_STOP_LOSS_FRACTION)
        target1_price = price * (1.0 - METAL_TARGET_PROFIT_FRACTION)

    return {
        "snapshot_id": str(row.get("id") or ""),
        "asset_class": normalized_asset,
        "symbol": str(row.get("symbol") or normalized_symbol),
        "source": str(row.get("source") or ""),
        "timeframe": "intraday",
        "observed_at": observed_at.isoformat(),
        "status": "confirmed",
        "last_price": price,
        "trend_strength": trend_strength,
        "risk_reward": 2.0 if entry_price is not None else None,
        "liquidity_score": None,
        "liquidity_source": "provider_order_book_unavailable",
        "unit": row.get("unit"),
        "provider_date": row.get("date"),
        "provider_time": row.get("time"),
        "entry_price": entry_price,
        "stop_loss_price": stop_loss_price,
        "target1_price": target1_price,
    }


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _parse_observed_at(row: Any) -> datetime | None:
    """Prefer the provider epoch; fall back to an explicit ISO fetch timestamp."""
    try:
        time_unix = int(row.get("time_unix"))
    except (AttributeError, TypeError, ValueError):
        time_unix = 0
    if time_unix > 0:
        try:
            return datetime.fromtimestamp(time_unix, tz=UTC)
        except (OverflowError, OSError, ValueError):
            pass
    return _parse_timestamp(row.get("fetched_at"))


def _parse_expiry(value: Any) -> date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    parsed = parse_market_date(value)
    return parsed.gregorian_date if parsed is not None else None


def _accuracy_gate(
    wins: int,
    trades: int,
    *,
    target: float,
    minimum_sample: int,
) -> tuple[float | None, str, list[str]]:
    reasons: list[str] = []
    if trades < minimum_sample:
        reasons.append("accuracy_sample_insufficient")
        return None, "insufficient_sample", reasons
    if wins < 0 or wins > trades:
        reasons.append("accuracy_observations_invalid")
        return None, "invalid", reasons
    accuracy = wins / trades
    if accuracy < target:
        reasons.append("accuracy_below_target")
        return accuracy, "failed", reasons
    return accuracy, "passed", reasons


async def load_server_accuracy_evidence(session: Any, snapshot: dict[str, Any]) -> tuple[int, int]:
    """Read measured outcomes from the database; never accept request counts.

    Only completed buy/sell outcomes generated no later than the current
    point-in-time snapshot are eligible.  A database/query failure returns no
    evidence so the caller remains fail-closed.
    """
    asset = str(snapshot.get("asset_class", "")).strip().lower()
    market = _ACCURACY_MARKET_BY_ASSET.get(asset)
    symbol = str(snapshot.get("symbol", "")).strip()
    source = _PRODUCT_SIGNAL_SOURCE_BY_ASSET.get(asset)
    timeframe = str(snapshot.get("timeframe") or "daily").strip().lower()
    observed_at = _parse_timestamp(snapshot.get("observed_at"))
    if not market or not symbol or not source or not timeframe or observed_at is None:
        return 0, 0

    try:
        from models.signal_accuracy import SignalAccuracyModel

        point_in_time = observed_at.replace(tzinfo=None)
        statement = select(SignalAccuracyModel.direction_correct).where(
            SignalAccuracyModel.market == market,
            SignalAccuracyModel.symbol == symbol,
            SignalAccuracyModel.source == source,
            SignalAccuracyModel.timeframe == timeframe,
            SignalAccuracyModel.direction.in_(("buy", "sell")),
            SignalAccuracyModel.direction_correct.is_not(None),
            SignalAccuracyModel.actual_return_pct.is_not(None),
            SignalAccuracyModel.generated_at.is_not(None),
            SignalAccuracyModel.generated_at <= point_in_time,
            SignalAccuracyModel.outcome_set_at.is_not(None),
            SignalAccuracyModel.outcome_set_at >= SignalAccuracyModel.generated_at,
            SignalAccuracyModel.outcome_set_at <= point_in_time,
        )
        async with asyncio.timeout(SERVER_ACCURACY_QUERY_TIMEOUT_SECONDS):
            values = list((await session.execute(statement)).scalars().all())
    except Exception as exc:  # noqa: BLE001 - fail closed on unavailable evidence
        logger.warning("Server accuracy evidence unavailable: %s", exc)
        return 0, 0

    return sum(value is True for value in values), len(values)


def _product_signal_id(snapshot: dict[str, Any], direction: str) -> str | None:
    """Build a deterministic, opaque id for one attested product snapshot."""
    snapshot_id = str(snapshot.get("snapshot_id", "")).strip()
    asset = str(snapshot.get("asset_class", "")).strip().lower()
    symbol = str(snapshot.get("symbol", "")).strip()
    timeframe = str(snapshot.get("timeframe") or "daily").strip().lower()
    if not snapshot_id or not asset or not symbol or direction not in {"buy", "sell"}:
        return None
    material = "|".join((asset, symbol, snapshot_id, timeframe, direction))
    return f"msp-{hashlib.sha256(material.encode('utf-8')).hexdigest()[:44]}"


async def record_product_signal_pending(
    session: Any,
    snapshot: dict[str, Any],
    verdict: dict[str, Any],
) -> str | None:
    """Persist one actionable product verdict for later point-in-time grading.

    Only a server-attested verdict that already passed all gates is eligible.
    The deterministic ``signal_id`` and ``WHERE NOT EXISTS`` make browser
    retries idempotent.  Any write/commit failure returns ``None`` so the API
    can downgrade the response to ``no_entry`` instead of presenting an
    actionable signal whose future outcome cannot be audited.
    """
    if verdict.get("entry_allowed") is not True:
        return None
    asset = str(snapshot.get("asset_class", "")).strip().lower()
    market = _ACCURACY_MARKET_BY_ASSET.get(asset)
    source = _PRODUCT_SIGNAL_SOURCE_BY_ASSET.get(asset)
    direction = str(verdict.get("signal", "")).strip().lower()
    signal_id = _product_signal_id(snapshot, direction)
    observed_at = _parse_timestamp(snapshot.get("observed_at"))
    plan = verdict.get("trade_plan")
    if not market or not source or not signal_id or observed_at is None or not isinstance(plan, dict):
        return None

    entry_price = _as_float(plan.get("entry_price"))
    stop_loss_price = _as_float(plan.get("stop_loss_price"))
    target1_price = _as_float(plan.get("target1_price"))
    target2_price = _as_float(plan.get("target2_price")) or target1_price
    signal_price = _as_float(snapshot.get("last_price"))
    evidence_score = _as_float(verdict.get("evidence_score"))
    trend_strength = _as_float(snapshot.get("trend_strength"))
    if (
        entry_price is None
        or stop_loss_price is None
        or target1_price is None
        or target2_price is None
        or signal_price is None
        or signal_price <= 0
    ):
        return None

    try:
        from core.ids import new_id

        await session.execute(
            text(
                """
                INSERT INTO signal_accuracy (
                    id, signal_id, symbol, market, source, direction, timeframe,
                    signal_price, signal_strength, signal_confidence,
                    target1_price, target2_price, stop_loss_price,
                    generated_at, notes
                )
                SELECT
                    :row_id, :signal_id, :symbol, :market, :source, :direction, :timeframe,
                    :signal_price, :signal_strength, :signal_confidence,
                    :target1_price, :target2_price, :stop_loss_price,
                    :generated_at, :notes
                WHERE NOT EXISTS (
                    SELECT 1 FROM signal_accuracy WHERE signal_id = :signal_id
                )
                """
            ),
            {
                "row_id": new_id("sacc"),
                "signal_id": signal_id,
                "symbol": str(snapshot.get("symbol", "")).strip(),
                "market": market,
                "source": source,
                "direction": direction,
                "timeframe": str(snapshot.get("timeframe") or "daily").strip().lower(),
                "signal_price": signal_price,
                "signal_strength": abs(trend_strength) if trend_strength is not None else None,
                "signal_confidence": evidence_score,
                "target1_price": target1_price,
                "target2_price": target2_price,
                "stop_loss_price": stop_loss_price,
                "generated_at": observed_at.replace(tzinfo=None),
                "notes": json.dumps(
                    {
                        "product": "market-signal-product",
                        "snapshot_id": str(snapshot.get("snapshot_id")),
                        "market_data_source": str(snapshot.get("source", "")),
                        "risk_free_source": snapshot.get("risk_free_source"),
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            },
        )
        await session.commit()
        return signal_id
    except Exception as exc:  # noqa: BLE001 - actionable output must fail closed
        with contextlib.suppress(Exception):
            await session.rollback()
        logger.warning("Product signal tracking unavailable: %s", exc)
        return None


def evaluate_market_signal(
    snapshot: dict[str, Any],
    *,
    historical_wins: int,
    historical_trades: int,
    target_accuracy: float = DEFAULT_TARGET_ACCURACY,
    minimum_accuracy_sample: int = DEFAULT_MIN_ACCURACY_SAMPLE,
    now: datetime | None = None,
    max_snapshot_age_minutes: int = DEFAULT_MAX_SNAPSHOT_AGE_MINUTES,
    accuracy_source: str = "provided_evidence",
    snapshot_attested: bool = True,
) -> dict[str, Any]:
    """Evaluate one point-in-time snapshot and return a UI-ready verdict.

    ``historical_wins``/``historical_trades`` must come from a walk-forward or
    otherwise out-of-sample evaluation.  Synthetic fixtures may test the
    contract, but they must not be used as production evidence.
    """
    # Product policy is a server invariant.  Callers may request stricter
    # thresholds, but neither an HTTP endpoint nor an internal job may weaken
    # the minimum evidence required for an actionable signal.
    effective_target_accuracy = max(DEFAULT_TARGET_ACCURACY, target_accuracy)
    effective_minimum_accuracy_sample = max(
        DEFAULT_MIN_ACCURACY_SAMPLE, minimum_accuracy_sample
    )
    asset = str(snapshot.get("asset_class", "")).strip().lower()
    reasons: list[str] = []
    if not snapshot_attested:
        reasons.append("snapshot_not_attested")
    if asset not in SUPPORTED_ASSETS:
        reasons.append("unsupported_asset_class")

    symbol = str(snapshot.get("symbol", "")).strip()
    if not symbol:
        reasons.append("symbol_missing")
    if not str(snapshot.get("source", "")).strip():
        reasons.append("data_source_missing")
    if snapshot.get("status") != "confirmed":
        reasons.append("data_not_confirmed")

    observed_at = _parse_timestamp(snapshot.get("observed_at"))
    if observed_at is None:
        reasons.append("observed_at_invalid")
    else:
        reference_now = (now or datetime.now(UTC)).astimezone(UTC)
        age_seconds = (reference_now - observed_at).total_seconds()
        if age_seconds < -60:
            reasons.append("data_from_future")
        elif age_seconds > max_snapshot_age_minutes * 60:
            reasons.append("data_stale")

    last_price = _as_float(snapshot.get("last_price"))
    if last_price is None or last_price <= 0:
        reasons.append("last_price_invalid")

    trend = _as_float(snapshot.get("trend_strength"))
    if trend is None or not -1 <= trend <= 1:
        reasons.append("trend_strength_invalid")

    risk_reward_raw = snapshot.get("risk_reward")
    risk_reward = _as_float(risk_reward_raw)
    if risk_reward_raw is None or (isinstance(risk_reward_raw, str) and not risk_reward_raw.strip()):
        reasons.append("risk_reward_unavailable")
    elif risk_reward is None or risk_reward < MIN_RISK_REWARD:
        reasons.append("risk_reward_below_minimum")

    liquidity = _as_float(snapshot.get("liquidity_score"))
    if liquidity is None or not 0 <= liquidity <= 1 or liquidity == 0:
        reasons.append("liquidity_not_sufficient")

    if asset == "option":
        risk_free_rate_raw = snapshot.get("risk_free_rate")
        risk_free_rate = _as_float(risk_free_rate_raw)
        if risk_free_rate_raw is None or (isinstance(risk_free_rate_raw, str) and not risk_free_rate_raw.strip()):
            reasons.append("risk_free_rate_unavailable")
        elif risk_free_rate is None or not 0 <= risk_free_rate <= 1:
            reasons.append("risk_free_rate_invalid")
        if not str(snapshot.get("risk_free_source", "")).strip():
            reasons.append("risk_free_source_unavailable")

        option_type = str(snapshot.get("option_type", "")).lower()
        if option_type not in {"call", "put"}:
            reasons.append("option_type_invalid")
        if (_as_float(snapshot.get("strike")) or 0) <= 0:
            reasons.append("option_strike_invalid")
        if (_as_float(snapshot.get("underlying_price")) or 0) <= 0:
            reasons.append("underlying_price_invalid")
        bid = _as_float(snapshot.get("bid"))
        ask = _as_float(snapshot.get("ask"))
        if bid is None or ask is None or bid <= 0 or ask < bid:
            reasons.append("option_quote_incomplete")
        implied_volatility_raw = snapshot.get("implied_volatility")
        implied_volatility = _as_float(implied_volatility_raw)
        if implied_volatility_raw is None or (isinstance(implied_volatility_raw, str) and not implied_volatility_raw.strip()):
            reasons.append("implied_volatility_unavailable")
        elif implied_volatility is None or implied_volatility <= 0:
            reasons.append("implied_volatility_invalid")
        expiry = _parse_expiry(snapshot.get("expiry"))
        if expiry is None:
            reasons.append("option_expiry_invalid")
        elif expiry <= today_tehran():
            reasons.append("option_expired")

        entry_price = _as_float(snapshot.get("entry_price"))
        stop_loss_price = _as_float(snapshot.get("stop_loss_price"))
        target1_price = _as_float(snapshot.get("target1_price"))
        if entry_price is None or stop_loss_price is None or target1_price is None:
            reasons.append("trade_plan_unavailable")
        elif entry_price <= 0 or stop_loss_price <= 0 or target1_price <= 0:
            reasons.append("trade_plan_invalid")

    accuracy, accuracy_gate, accuracy_reasons = _accuracy_gate(
        int(historical_wins),
        int(historical_trades),
        target=effective_target_accuracy,
        minimum_sample=effective_minimum_accuracy_sample,
    )
    reasons.extend(accuracy_reasons)

    direction = "no_entry"
    if trend is not None:
        if trend >= MIN_DIRECTIONAL_EDGE:
            direction = "buy"
        elif trend <= -MIN_DIRECTIONAL_EDGE:
            direction = "sell"
        else:
            reasons.append("no_directional_edge")

    if asset == "option":
        entry_price = _as_float(snapshot.get("entry_price"))
        stop_loss_price = _as_float(snapshot.get("stop_loss_price"))
        target1_price = _as_float(snapshot.get("target1_price"))
        inconsistent = False
        if entry_price is not None and stop_loss_price is not None and target1_price is not None:
            inconsistent = (
                direction == "buy"
                and (stop_loss_price >= entry_price or target1_price <= entry_price)
            ) or (
                direction == "sell"
                and (stop_loss_price <= entry_price or target1_price >= entry_price)
            )
        if inconsistent:
            reasons.append("trade_plan_inconsistent")

    evidence_score = None
    if trend is not None and risk_reward is not None and liquidity is not None:
        evidence_score = round(
            min(1.0, (abs(trend) * 0.45) + (min(risk_reward / 3.0, 1.0) * 0.30) + (liquidity * 0.25)),
            3,
        )
        if evidence_score < DEFAULT_TARGET_ACCURACY:
            reasons.append("signal_score_below_target")

    blocked = bool(reasons) or direction == "no_entry" or accuracy_gate != "passed"
    trade_plan = None
    if (
        asset in SUPPORTED_ASSETS
        and _as_float(snapshot.get("entry_price")) is not None
        and _as_float(snapshot.get("stop_loss_price")) is not None
        and _as_float(snapshot.get("target1_price")) is not None
    ):
        trade_plan = {
            "entry_price": _as_float(snapshot.get("entry_price")),
            "stop_loss_price": _as_float(snapshot.get("stop_loss_price")),
            "target1_price": _as_float(snapshot.get("target1_price")),
            "risk_reward": risk_reward,
        }
    return {
        "product": "market-signal-product",
        "asset_class": asset,
        "symbol": symbol,
        "signal": direction if not blocked else "no_entry",
        "entry_allowed": not blocked,
        "evidence_score": evidence_score,
        "trade_plan": trade_plan,
        "blocked_reasons": list(dict.fromkeys(reasons)),
        "validation": {
            "accuracy": accuracy,
            "accuracy_target": effective_target_accuracy,
            "accuracy_gate": accuracy_gate,
            "accuracy_source": accuracy_source,
            "snapshot_attested": snapshot_attested,
            "sample_size": int(historical_trades),
            "data_status": "blocked" if reasons else "ready",
        },
        "disclaimer": "سیگنال تحلیلی است؛ دقت تاریخی تضمین آینده نیست و اجرای معامله با کاربر است.",
    }
