"""Screener Service — Multi-Stage Pipeline for Smart Money Stock Selection.

5-Phase Architecture (matching the mathematical spec):
  1. Liquidity Screening   — RVOL, value turnover, minimum value
  2. Power & Ownership     — Buyer power, net real money flow, concentration
  3. Price Structure       — Compression, relative strength, close location
  4. Order Flow            — Absorption, microstructure, order imbalance
  5. Trigger Score         — Breakout readiness, resistance proximity

Each phase produces a sub-score in [0, 1].  The final Smart Money Composite
Score (SMC) is the primary ranking metric.

Data Sources (all real, no synthetic/mock data):
  - brsapi_symbol_snapshots  — realtime quote (price, volume, orderbook, real/legal)
  - brsapi_historical_daily  — daily OHLCV history
  - brsapi_historical_real_legal — daily real/legal buy/sell breakdown
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import time
from collections import OrderedDict
from collections.abc import Hashable
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

from core.logging import get_logger
from services.smart_money.scoring_engine import ScoringEngine

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# TTL Cache with periodic purge and hard eviction bounds
# ---------------------------------------------------------------------------


class _CacheManager:
    """Thread-safe (asyncio single-thread) TTL cache with LRU eviction.

    Features:
      - TTL-based expiry (entries older than ``ttl`` seconds are evicted)
      - Periodic purge on every access (not just when size exceeds limit)
      - Hard eviction of oldest entries when ``max_size`` is exceeded
      - LRU semantics: accessing an entry refreshes its timestamp

    Args:
        max_size: Maximum number of entries before hard eviction kicks in.
        ttl: Time-to-live in seconds. Entries older than this are evicted.
        purge_interval: Minimum seconds between periodic purges (default: 5s).
    """

    def __init__(self, max_size: int = 200, ttl: float = 30.0, purge_interval: float = 5.0) -> None:
        self._max_size = max_size
        self._ttl = ttl
        self._purge_interval = purge_interval
        self._store: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()
        self._last_purge: float = time.time()
        self._total_hits: int = 0
        self._total_misses: int = 0
        self._total_evictions: int = 0

    def get(self, key: Hashable) -> Any | None:
        """Retrieve a cached value, refreshing its LRU position.

        Returns the cached value if it exists and hasn't expired, else None.
        """
        entry = self._store.get(key)
        if entry is None:
            self._total_misses += 1
            return None

        ts, value = entry
        now = time.time()
        if now - ts > self._ttl:
            # Expired — remove and treat as miss
            del self._store[key]
            self._total_misses += 1
            return None

        # Move to end (most-recently used) and refresh timestamp
        del self._store[key]
        self._store[key] = (now, value)
        self._total_hits += 1
        return value

    def put(self, key: Hashable, value: Any) -> None:
        """Insert or update a cache entry, evicting if necessary."""
        now = time.time()

        # If key exists, update in-place (move to end)
        if key in self._store:
            self._store[key] = (now, value)
            self._store.move_to_end(key)
            return

        # Periodic purge before insertion
        if now - self._last_purge >= self._purge_interval:
            self._purge_expired()
            self._last_purge = now

        # Hard eviction if still over limit (evict oldest / least-recently used)
        # After purge, at most 1 over capacity — single popitem suffices
        if len(self._store) >= self._max_size:
            evicted_key, _ = self._store.popitem(last=False)  # remove oldest
            self._total_evictions += 1
            logger.debug("Cache hard-evicted: %s (total evictions: %d)", evicted_key, self._total_evictions)

        self._store[key] = (now, value)

    def _purge_expired(self) -> int:
        """Remove all expired entries. Returns the number of entries removed."""
        now = time.time()
        expired = [k for k, (ts, _) in self._store.items() if now - ts > self._ttl]
        for k in expired:
            del self._store[k]
        if expired:
            logger.debug("Cache purged %d expired entries (remaining: %d)", len(expired), len(self._store))
        return len(expired)

    def clear(self) -> None:
        """Clear all cache entries."""
        self._store.clear()

    @property
    def size(self) -> int:
        """Current number of entries in the cache."""
        return len(self._store)

    @property
    def stats(self) -> dict[str, Any]:
        """Cache statistics for monitoring."""
        total = self._total_hits + self._total_misses
        return {
            "size": len(self._store),
            "max_size": self._max_size,
            "hits": self._total_hits,
            "misses": self._total_misses,
            "hit_rate_pct": round(self._total_hits / total * 100, 1) if total else 0.0,
            "evictions": self._total_evictions,
            "ttl_seconds": self._ttl,
        }


# ---------------------------------------------------------------------------
# Filter helpers
# ---------------------------------------------------------------------------


def _parse_numeric(value: Any) -> float | None:
    """Convert a value to float, tolerating Persian/English formatting.

    Handles strings with commas, thousand separators, and percent signs.
    Returns None if the value cannot be parsed as a number.
    """
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "").replace("٬", "").replace("٫", ".").replace("−", "-")
        value = cleaned.removesuffix("%").removesuffix("٪").strip()
    elif not isinstance(value, (int, float, Decimal)):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _is_numeric(value: Any) -> bool:
    return _parse_numeric(value) is not None


def screener_input_key(*values: Any) -> str:
    """Use all observed inputs, including earlier bars and real/legal fields."""
    payload = json.dumps(values, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _number(value: Any, default: float = 0.0) -> float:
    parsed = _parse_numeric(value)
    return parsed if parsed is not None else default


def _usable_snapshot(snap: dict[str, Any]) -> bool:
    raw = snap.get("_snapshot") or snap
    return _number(raw.get("price_close")) > 0


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class ScreenedSymbol:
    """Result of running the full pipeline on one instrument."""

    symbol: str
    name: str
    market: str
    industry: str
    last_price: float
    change_pct: float
    volume: int
    value: float

    # Phase scores (0 – 1)
    liquidity_score: float = 0.0
    power_score: float = 0.0
    structure_score: float = 0.0
    orderflow_score: float = 0.0
    trigger_score: float = 0.0

    # Composite
    smc_score: float = 0.0
    phase: str = "neutral"

    # Extra info
    rank: int = 0
    reason: str = ""
    details: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Real data builders — map DB snapshots to engine-expected dicts
# ---------------------------------------------------------------------------


def build_real_quote_from_snapshot(snap: dict[str, Any]) -> dict[str, Any]:
    """Build engine quote dict directly from a brsapi_symbol_snapshots row.

    All values are real — no random/mock data.
    """
    close = _number(snap.get("price_close"))
    open_ = _number(snap.get("price_first"), close)
    high = _number(snap.get("price_max"), close)
    low = _number(snap.get("price_min"), close)
    last = _number(snap.get("price_last"), close)
    volume = int(max(0.0, _number(snap.get("trade_volume"))))
    value = max(0.0, _number(snap.get("trade_value")))

    # Real / Legal volumes and counts from snapshot
    buy_real_vol = int(max(0.0, _number(snap.get("buy_real_volume"))))
    buy_legal_vol = int(max(0.0, _number(snap.get("buy_legal_volume"))))
    sell_real_vol = int(max(0.0, _number(snap.get("sell_real_volume"))))
    sell_legal_vol = int(max(0.0, _number(snap.get("sell_legal_volume"))))
    buy_real_cnt = int(max(0.0, _number(snap.get("buy_real_count"))))
    buy_legal_cnt = int(max(0.0, _number(snap.get("buy_legal_count"))))
    sell_real_cnt = int(max(0.0, _number(snap.get("sell_real_count"))))
    sell_legal_cnt = int(max(0.0, _number(snap.get("sell_legal_count"))))

    total_buy_vol = buy_real_vol + buy_legal_vol
    total_sell_vol = sell_real_vol + sell_legal_vol
    total_buy_cnt = buy_real_cnt + buy_legal_cnt
    total_sell_cnt = sell_real_cnt + sell_legal_cnt

    # avg_buy / avg_sell = average trade size per order
    avg_buy = (total_buy_vol / total_buy_cnt) if total_buy_cnt > 0 else 0.0
    avg_sell = (total_sell_vol / total_sell_cnt) if total_sell_cnt > 0 else 0.0

    # real_buy_value / real_sell_value = value of real (حقیقی) trades
    # Approximate: real volume * average price of that day
    avg_price = (high + low + close) / 3.0 if (high + low + close) > 0 else close or 1.0
    real_buy_value = buy_real_vol * avg_price
    real_sell_value = sell_real_vol * avg_price

    return {
        "symbol": snap.get("symbol", ""),
        "price_open": open_,
        "price_close": close,
        "price_high": high,
        "price_low": low,
        "price_last": last,
        "price_change": _number(snap.get("price_last_change")),
        "price_change_pct": _number(snap.get("price_last_change_pct")),
        "volume": volume,
        "value": value,
        "trade_count": _parse_numeric(snap.get("trade_count")),
        "avg_buy": avg_buy,
        "avg_sell": avg_sell,
        "real_buy_value": real_buy_value,
        "real_sell_value": real_sell_value,
        "real_buy_count": buy_real_cnt,
        "real_sell_count": sell_real_cnt,
        "date": snap.get("date", ""),
        "time": snap.get("time", ""),
        "snapshot_fetched_at": str(snap["fetched_at"]) if snap.get("fetched_at") is not None else None,
    }


def build_real_history_from_rows(
    daily_rows: list[dict[str, Any]],
    rl_rows: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build engine history list from real brsapi_historical_daily rows,
    enriched with real/legal data from brsapi_historical_real_legal.

    Returns list sorted oldest-first (engine expects chronological order).
    """
    if not daily_rows:
        return []

    # Build lookup for real/legal data by date
    rl_by_date: dict[str, dict[str, Any]] = {}
    if rl_rows:
        for r in rl_rows:
            dt = r.get("date", "")
            if dt:
                rl_by_date[dt] = r

    history: list[dict[str, Any]] = []
    for row in daily_rows:
        dt = row.get("date", "")
        close = _number(row.get("price_close"))
        if close <= 0:
            continue
        open_ = _number(row.get("price_first"), close)
        high = _number(row.get("price_max"), close)
        low = _number(row.get("price_min"), close)
        last = _number(row.get("price_last"), close)
        volume = int(max(0.0, _number(row.get("trade_volume"))))
        value = max(0.0, _number(row.get("trade_value")))

        # Merge real/legal data if available
        rl = rl_by_date.get(dt, {})
        buy_real_vol = int(max(0.0, _number(rl.get("buy_real_volume"))))
        sell_real_vol = int(max(0.0, _number(rl.get("sell_real_volume"))))
        buy_real_cnt = int(max(0.0, _number(rl.get("buy_real_count"))))
        sell_real_cnt = int(max(0.0, _number(rl.get("sell_real_count"))))
        buy_legal_vol = int(max(0.0, _number(rl.get("buy_legal_volume"))))
        sell_legal_vol = int(max(0.0, _number(rl.get("sell_legal_volume"))))
        buy_legal_cnt = int(max(0.0, _number(rl.get("buy_legal_count"))))
        sell_legal_cnt = int(max(0.0, _number(rl.get("sell_legal_count"))))

        total_buy_vol = buy_real_vol + buy_legal_vol
        total_sell_vol = sell_real_vol + sell_legal_vol
        total_buy_cnt = buy_real_cnt + buy_legal_cnt
        total_sell_cnt = sell_real_cnt + sell_legal_cnt

        avg_buy = (total_buy_vol / total_buy_cnt) if total_buy_cnt > 0 else 0.0
        avg_sell = (total_sell_vol / total_sell_cnt) if total_sell_cnt > 0 else 0.0

        avg_price = (high + low + close) / 3.0 if (high + low + close) > 0 else close or 1.0
        real_buy_value = buy_real_vol * avg_price
        real_sell_value = sell_real_vol * avg_price

        history.append(
            {
                "symbol": row.get("symbol", ""),
                "date": dt,
                "price_open": open_,
                "price_close": close,
                "price_high": high,
                "price_low": low,
                "price_last": last,
                "volume": volume,
                "value": value,
                "trade_count": _parse_numeric(row.get("trade_count")),
                "avg_buy": avg_buy,
                "avg_sell": avg_sell,
                "real_buy_value": real_buy_value,
                "real_sell_value": real_sell_value,
                "real_buy_count": buy_real_cnt,
                "real_sell_count": sell_real_cnt,
            }
        )

    # Sort oldest first
    history.sort(key=lambda h: h.get("date", ""))
    return history


# ---------------------------------------------------------------------------
# Filter value extraction — maps field names to real snapshot data
# ---------------------------------------------------------------------------


#: Comprehensive filter field catalog.
#: Maps user-facing field names to ScreenedSymbol attributes or details keys.
_FILTER_FIELD_MAP: dict[str, str] = {
    # ── Core info ──
    "symbol": "symbol",
    "name": "name",
    "market": "market",
    "industry": "industry",
    "sector": "industry",
    # ── Smart Money composite / phase scores ──
    "smc_score": "smc_score",
    "smart_money_score": "smc_score",
    "liquidity_score": "liquidity_score",
    "power_score": "power_score",
    "structure_score": "structure_score",
    "orderflow_score": "orderflow_score",
    "order_flow_score": "orderflow_score",
    "trigger_score": "trigger_score",
    "phase": "phase",
    # ── Price & change ──
    "last_price": "last_price",
    "price": "last_price",
    "close": "last_price",
    "change_pct": "change_pct",
    "price_change_pct": "change_pct",
    "price_change_value": "price_change_value",
    "price_change": "price_change_value",
    "price_first": "price_first",
    "open": "price_first",
    "price_yesterday": "price_yesterday",
    "price_min": "price_min",
    "low": "price_min",
    "price_max": "price_max",
    "high": "price_max",
    # ── Volume / turnover ──
    "volume": "volume",
    "trade_volume": "volume",
    "value": "value",
    "trade_value": "value",
    "turnover": "value",
    "trade_count": "trade_count",
    "trades": "trade_count",
    "shares_count": "shares_count",
    # ── Fundamental ──
    "pe_ratio": "pe_ratio",
    "pe": "pe_ratio",
    "p/e": "pe_ratio",
    "eps": "eps",
    "market_value": "market_value",
    "market_cap": "market_value",
    "roe": "roe",
    "debt_to_equity": "debt_to_equity",
    "d/e": "debt_to_equity",
    "net_margin": "net_margin",
    # ── V2 advanced analytics (stored in item.details by V2 engine) ──
    "rsi": "rsi",
    "rsi_14": "rsi",
    "macd_histogram": "macd_histogram",
    "macd": "macd_histogram",
    "bb_pct": "bb_pct",
    "bollinger_pct": "bb_pct",
    "atr_pct": "atr_pct",
    "atr": "atr_pct",
    "adx": "adx",
    "trend_strength": "trend_strength",
    "pattern_confidence": "pattern_confidence",
    "technical_score": "technical_score",
    "momentum_score": "momentum_score",
    "risk_score": "risk_score",
    "composite_score": "composite_score",
    "support_level": "support_level",
    "resistance_level": "resistance_level",
    "distance_to_support": "distance_to_support",
    "distance_to_resistance": "distance_to_resistance",
    "poc_price": "poc_price",
    "value_area_high": "value_area_high",
    "value_area_low": "value_area_low",
    "volume_trend": "volume_trend",
    "volatility_regime": "volatility_regime",
    "trend_direction": "trend_direction",
    "pattern_signal": "pattern_signal",
    "cci": "cci",
    "mfi": "mfi",
    "williams_r": "williams_r",
    "williams": "williams_r",
    "stochastic_k": "stochastic_k",
    "stochastic": "stochastic_k",
    "composite_signal": "composite_signal",
}

_TEXT_SCREEN_FIELDS = frozenset({
    "symbol", "name", "market", "industry", "phase", "volume_trend", "volatility_regime",
    "trend_direction", "pattern_signal", "composite_signal",
})


def _get_filter_value(item: ScreenedSymbol, watch: dict[str, Any], field: str) -> float | str | None:
    """Extract a value (numeric or string) from the screened item or watch data.

    Numeric values are returned as float, including formatted strings such as
    ``"1,234"`` or ``"12.5%"``. Non-numeric strings are returned as-is.
    """
    if not field:
        return None

    mapped = _FILTER_FIELD_MAP.get(field.lower(), field.lower())
    details = item.details or {}

    candidates: list[Any] = []
    if hasattr(item, mapped):
        candidates.append(getattr(item, mapped, None))
    candidates.append(details.get(mapped))
    if isinstance(watch, dict):
        candidates.extend(
            [
                watch.get(mapped),
                watch.get(field.lower()),
                watch.get(f"price_{field.lower()}"),
                watch.get(f"trade_{field.lower()}"),
            ]
        )

    for val in candidates:
        if val is None:
            continue
        if isinstance(val, bool):
            # Treat booleans as numeric 0/1 so operators like gte/lte work
            return float(int(val))
        if isinstance(val, (int, float, Decimal)):
            numeric = _parse_numeric(val)
            if numeric is not None:
                return numeric
            continue
        if isinstance(val, str) and val.strip():
            numeric = _parse_numeric(val)
            if numeric is not None:
                return numeric
            if mapped in _TEXT_SCREEN_FIELDS:
                return val

    return None


def _get_sort_value(item: ScreenedSymbol, field: str) -> float:
    """Safe sort-key helper: returns the numeric value or 0.0 if None.

    Unlike `_get_filter_value(..., {}, ...) or 0.0`, this correctly preserves
    actual zero values (e.g. pe_ratio=0) rather than treating them as falsy.
    """
    if not field:
        return 0.0

    mapped = _FILTER_FIELD_MAP.get(field.lower(), field.lower())

    # 1. Direct attribute on ScreenedSymbol
    val = getattr(item, mapped, None)
    if val is not None:
        with contextlib.suppress(ValueError, TypeError):
            return float(val) if not isinstance(val, bool) else float(int(val))

    # 2. Inside details dict
    details = item.details or {}
    val = details.get(mapped)
    if val is not None:
        with contextlib.suppress(ValueError, TypeError):
            return float(val) if not isinstance(val, bool) else float(int(val))

    # 3. Fall back to 0.0 (sort-safe default)
    return 0.0


def _sort_screened_symbols(results: list[ScreenedSymbol], watch_map: dict[str, dict[str, Any]], field: str, reverse: bool) -> None:
    measured = []
    absent = []
    for row in sorted(results, key=lambda row: row.symbol):
        value = _get_filter_value(row, watch_map.get(row.symbol, {}), field)
        if value is None:
            absent.append(row)
            continue
        number = _parse_numeric(value)
        measured.append(((0, number) if number is not None else (1, str(value).casefold()), row))
    measured.sort(key=lambda pair: pair[0], reverse=reverse)
    results[:] = [row for _, row in measured] + absent


# ---------------------------------------------------------------------------
# Screener pipeline
# ---------------------------------------------------------------------------


class ScreenerPipeline:
    """5-phase pipeline that scores a single instrument via the Smart Money engine."""

    _score_cache = _CacheManager(max_size=300, ttl=30.0, purge_interval=5.0)

    def __init__(self) -> None:
        self._engine = ScoringEngine()

    @classmethod
    def _cache_key(cls, symbol: str, quote: dict[str, Any], history: list[dict[str, Any]]) -> str:
        return screener_input_key(symbol, quote, history)

    def run(
        self,
        symbol: str,
        name: str,
        market: str,
        industry: str,
        quote: dict[str, Any],
        history: list[dict[str, Any]],
    ) -> ScreenedSymbol:
        cache_key = self._cache_key(symbol, quote, history)
        cached = self._score_cache.get(cache_key)
        if cached is not None:
            return replace(cached, name=name, market=market, industry=industry, details=cached.details.copy())

        try:
            result = self._engine.analyze(quote, history)
        except Exception as exc:
            logger.warning("Screener engine failed for %s: %s", symbol, exc)
            return ScreenedSymbol(
                symbol=symbol,
                name=name,
                market=market,
                industry=industry,
                last_price=quote.get("price_close", 0.0),
                change_pct=0.0,
                volume=int(quote.get("volume", 0)),
                value=float(quote.get("value", 0)),
                reason=f"Engine error: {exc}",
            )

        scores = result.get("scores", {})
        penalties = result.get("penalties", {})
        features = result.get("features", {})
        smc = result.get("smart_money_score", 0.0)
        phase = result.get("phase", "neutral")

        # Phase scores
        rvol_n = features.get("rvol_n", 0.0)
        vtr_n = features.get("vtr_n", 0.0)
        pvs = scores.get("accumulation", 0.0)
        liquidity_score = min(1.0, max(0.0, 0.35 * rvol_n + 0.35 * vtr_n + 0.30 * pvs))

        bp_n = features.get("bp_n", 0.0)
        nrmf_n = features.get("nrmf_n", 0.0)
        bc_n = features.get("bc_n", 0.0)
        power_score = min(
            1.0, max(0.0, 0.40 * bp_n + 0.30 * nrmf_n + 0.15 * bc_n + 0.15 * scores.get("buyer_power", 0.0))
        )

        rec_n = features.get("rec_n", 0.0)
        clv_n = features.get("clv_n", 0.0)
        rrs = scores.get("breakout_readiness", 0.0)
        ess = scores.get("float_lock", 0.0)
        structure_score = min(1.0, max(0.0, 0.25 * clv_n + 0.25 * rec_n + 0.25 * rrs + 0.25 * ess))

        lss_n = features.get("lss_n", 0.0)
        rmr_n = features.get("rmr_n", 0.0)
        abs_score = scores.get("absorption", 0.0)
        dry_n = features.get("dry_n", 0.0)
        orderflow_score = min(
            1.0,
            max(
                0.0,
                0.30 * abs_score
                + 0.20 * lss_n
                + 0.20 * rmr_n
                + 0.15 * dry_n
                + 0.15 * scores.get("microstructure", 0.0),
            ),
        )

        br = scores.get("breakout_readiness", 0.0)
        trigger_score = min(1.0, max(0.0, 0.60 * br + 0.20 * rrs + 0.10 * abs_score + 0.10 * ess))

        # Composite with penalties
        dist_risk = penalties.get("distribution_risk", 0.0)
        fake_risk = penalties.get("fake_breakout_risk", 0.0)
        dead_comp = penalties.get("dead_compression", 0.0)
        penalty_factor = 1.0 - 0.15 * dist_risk - 0.10 * fake_risk - 0.08 * dead_comp
        smc_adjusted = max(0.0, smc * max(0.0, penalty_factor))

        reasons = []
        if liquidity_score > 0.6:
            reasons.append("نقدشوندگی بالا")
        if power_score > 0.6:
            reasons.append("ورود پول قوی")
        if structure_score > 0.6:
            reasons.append("ساختار قیمتی مستحکم")
        if orderflow_score > 0.6:
            reasons.append("جذب عرضه فعال")
        if trigger_score > 0.6:
            reasons.append("آماده شکست")
        reason = " · ".join(reasons) if reasons else ("در حال نظارت" if smc_adjusted > 0.4 else "ضعیف")

        details = {
            "liquidity_score": round(liquidity_score, 4),
            "power_score": round(power_score, 4),
            "structure_score": round(structure_score, 4),
            "orderflow_score": round(orderflow_score, 4),
            "trigger_score": round(trigger_score, 4),
            "smc_score": round(smc_adjusted, 4),
            "rvol_n": round(rvol_n, 4),
            "bp_n": round(bp_n, 4),
            "nrmf_n": round(nrmf_n, 4),
            "clv_n": round(clv_n, 4),
            "rec_n": round(rec_n, 4),
            "abs_score": round(abs_score, 4),
        }
        details.update({k: round(v, 4) for k, v in features.items() if isinstance(v, float) and math.isfinite(v) and k not in details})

        if quote.get("snapshot_fetched_at"):
            details["snapshot_fetched_at"] = quote["snapshot_fetched_at"]
        if quote.get("time"):
            details["provider_quote_time"] = str(quote["time"])

        result_obj = ScreenedSymbol(
            symbol=symbol,
            name=name,
            market=market,
            industry=industry,
            last_price=quote.get("price_close", 0.0),
            change_pct=quote.get("price_change_pct", 0.0),
            volume=int(quote.get("volume", 0)),
            value=float(quote.get("value", 0)),
            liquidity_score=round(liquidity_score, 4),
            power_score=round(power_score, 4),
            structure_score=round(structure_score, 4),
            orderflow_score=round(orderflow_score, 4),
            trigger_score=round(trigger_score, 4),
            smc_score=round(smc_adjusted, 4),
            phase=phase,
            reason=reason,
            details=details,
        )

        self._score_cache.put(cache_key, replace(result_obj, details=result_obj.details.copy()))
        return result_obj


# ---------------------------------------------------------------------------
# Public service
# ---------------------------------------------------------------------------


class ScreenerService:
    """Main screener service — run the pipeline over a list of instruments.

    Uses real data from PostgreSQL:
      - brsapi_symbol_snapshots for current quote
      - brsapi_historical_daily for daily history
      - brsapi_historical_real_legal for real/legal breakdown

    history_limit: how many days of history to fetch per symbol (default 60).
    """

    _prebuilt_cache = _CacheManager(max_size=200, ttl=20.0, purge_interval=5.0)

    def __init__(self, session=None, history_limit: int = 60) -> None:
        self._pipeline = ScreenerPipeline()
        self._session = session
        self._history_limit = history_limit
        self._history_namespace = object()

    async def _fetch_real_history(self, symbol: str, ins_id: str | None = None) -> list[dict[str, Any]]:
        """Fetch real daily history + real/legal from PostgreSQL."""
        if self._session is None:
            return []

        from core.database import text

        # Fetch daily OHLCV using the trade date, not the legacy view's fetch date.
        daily_identity = "dh.ins_id = :ins_id" if ins_id else "dh.symbol = :sym"
        params = {"ins_id": ins_id, "lim": self._history_limit} if ins_id else {"sym": symbol, "lim": self._history_limit}
        daily_q = text(f"""
            SELECT dh.symbol, jalali_to_gregorian(dh.date) AS date,
                   dh.price_first, dh.price_close, dh.price_max, dh.price_min, dh.price_last,
                   dh.trade_volume, dh.trade_value, dh.trade_count
            FROM brsapi_historical_daily dh
            WHERE {daily_identity} AND jalali_to_gregorian(dh.date) IS NOT NULL
            ORDER BY jalali_to_gregorian(dh.date) DESC
            LIMIT :lim
        """)
        result = await self._session.execute(daily_q, params)
        daily_rows = [dict(row._mapping) for row in result.fetchall()]

        if not daily_rows:
            return []

        if ins_id:
            # Use the same stable exchange identity for the real/legal leg;
            # a same-name or reused ticker must not contribute another book.
            rl_q = text("""
                SELECT symbol, jalali_to_gregorian(date) AS date,
                       buy_real_volume, sell_real_volume, buy_real_count, sell_real_count,
                       buy_legal_volume, sell_legal_volume, buy_legal_count, sell_legal_count
                FROM brsapi_historical_real_legal
                WHERE ins_id = :ins_id AND jalali_to_gregorian(date) IS NOT NULL
                ORDER BY jalali_to_gregorian(date) DESC
                LIMIT :lim
            """)
            rl_result = await self._session.execute(rl_q, params)
            return build_real_history_from_rows(daily_rows, [dict(row._mapping) for row in rl_result.fetchall()])

        # Legacy fallback for snapshots whose provider identifier is absent.
        rl_q = text("""
            SELECT s.symbol, drl.trade_date as date,
                   drl.real_buy_volume as buy_real_volume,
                   drl.real_sell_volume as sell_real_volume,
                   drl.real_buy_count as buy_real_count,
                   drl.real_sell_count as sell_real_count,
                   drl.legal_buy_volume as buy_legal_volume,
                   drl.legal_sell_volume as sell_legal_volume,
                   drl.legal_buy_count as buy_legal_count,
                   drl.legal_sell_count as sell_legal_count
            FROM daily_real_legal drl
            JOIN symbols s ON s.id = drl.symbol_id
            WHERE s.symbol = :sym
            ORDER BY drl.trade_date DESC
            LIMIT :lim
        """)
        rl_result = await self._session.execute(rl_q, {"sym": symbol, "lim": self._history_limit})
        rl_rows = [dict(row._mapping) for row in rl_result.fetchall()]

        return build_real_history_from_rows(daily_rows, rl_rows)

    def _prebuild_sync(
        self, snap: dict[str, Any], history: list[dict[str, Any]]
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Build quote from snapshot (sync) + pre-fetched history."""
        quote = build_real_quote_from_snapshot(snap)
        return quote, history

    async def _prebuild(self, snap: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Build quote + fetch real history for a snapshot row."""
        sym = snap.get("symbol", "")

        raw = snap.get("_snapshot") or snap
        quote = build_real_quote_from_snapshot(raw)
        ins_id = str(raw["ins_id"]) if raw.get("ins_id") else None
        if quote["price_close"] <= 0:
            return quote, []
        cache_key = self._history_cache_key(sym, ins_id)
        history = self._prebuilt_cache.get(cache_key)
        if history is None:
            history = await self._fetch_real_history(sym, ins_id) if ins_id else await self._fetch_real_history(sym)
            self._prebuilt_cache.put(cache_key, history)
        return quote, history

    def _history_cache_key(self, symbol: str, ins_id: str | None = None) -> tuple[Any, int, str, str | None]:
        # A session/scope's data must not be reused across independent sources.
        return (self._history_namespace, self._history_limit, symbol, ins_id)

    async def _fetch_fundamental_data(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        """Fetch Codal fundamental data for a list of symbols."""
        if self._session is None or not symbols:
            return {}

        from core.database import text

        placeholders = ", ".join([f":sym{i}" for i in range(len(symbols))])
        params = {f"sym{i}": sym for i, sym in enumerate(symbols)}

        result = await self._session.execute(
            text(f"""
            SELECT symbol, pe_ratio, roe, debt_to_equity, net_margin, eps
            FROM codal_financial_summary
            WHERE symbol IN ({placeholders})
        """),
            params,
        )

        return {
            row[0]: {
                "pe_ratio": _parse_numeric(row[1]),
                "roe": _parse_numeric(row[2]),
                "debt_to_equity": _parse_numeric(row[3]),
                "net_margin": _parse_numeric(row[4]),
                "eps": _parse_numeric(row[5]),
            }
            for row in result.fetchall()
        }

    def _apply_fundamental_filter(
        self,
        instruments: list[dict[str, Any]],
        fundamental_data: dict[str, dict[str, Any]],
        max_debt_to_equity: float = 5.0,
        min_roe: float = 0.0,
        *,
        strict_missing: bool = False,
    ) -> list[dict[str, Any]]:
        """Filter instruments based on fundamental criteria.

        Phase 0: Pre-filter based on Codal financial data.
        - Remove stocks with Debt-to-Equity > max_debt_to_equity
        - Remove stocks with ROE < min_roe (negative profitability)
        """
        filtered = []
        for instr in instruments:
            sym = instr.get("symbol", "")
            fund = fundamental_data.get(sym)

            if fund is None and not strict_missing:
                # No fundamental data available — keep (don't filter out unknowns)
                filtered.append(instr)
                continue

            # Filter: Debt-to-Equity too high
            fund = fund or {}
            dte = _parse_numeric(fund.get("debt_to_equity"))
            dte_enabled = not strict_missing or max_debt_to_equity != 5.0
            if dte_enabled and ((dte is None and strict_missing) or (dte is not None and dte > max_debt_to_equity)):
                logger.debug("Filtered %s: D/E=%s does not meet maximum %s", sym, dte, max_debt_to_equity)
                continue

            # Filter: ROE negative
            roe = _parse_numeric(fund.get("roe"))
            roe_enabled = not strict_missing or min_roe != 0.0
            if roe_enabled and ((roe is None and strict_missing) or (roe is not None and roe < min_roe)):
                logger.debug("Filtered %s: ROE=%s does not meet minimum %s", sym, roe, min_roe)
                continue

            filtered.append(instr)

        return filtered

    async def screen(
        self,
        instruments: list[dict[str, Any]],
        market_watch: list[dict[str, Any]],
        sort_by: str = "smc_score",
        sort_order: str = "desc",
        limit: int = 50,
        min_score: float = 0.0,
        market: str | None = None,
        page: int | None = None,
        page_size: int | None = None,
        max_debt_to_equity: float = 5.0,
        min_roe: float = 0.0,
    ) -> tuple[list[ScreenedSymbol], dict[str, Any]]:
        """Run the full pipeline (Phase 0: fundamental filter + 5-phase Smart Money) over instruments."""
        watch_map: dict[str, dict[str, Any]] = {}
        for w_item in market_watch:
            watch_map[w_item.get("symbol", "")] = w_item

        # Phase 0: Apply fundamental filter if thresholds are meaningful
        # Only run if the user explicitly set non-default thresholds
        if max_debt_to_equity != 5.0 or min_roe != 0.0:
            all_syms = [i.get("symbol", "") for i in instruments if i.get("symbol")]
            fundamental_data = await self._fetch_fundamental_data(all_syms)
            instruments = self._apply_fundamental_filter(
                instruments,
                fundamental_data,
                max_debt_to_equity=max_debt_to_equity,
                min_roe=min_roe,
                strict_missing=True,
            )

        results: list[ScreenedSymbol] = []
        for instr in instruments:
            sym = instr.get("symbol", "")
            if market and instr.get("market") != market:
                continue
            w = watch_map.get(sym)
            if not w:
                continue

            quote, history = await self._prebuild(w)
            if _number(quote.get("price_close")) <= 0:
                continue

            item = self._pipeline.run(
                symbol=sym,
                name=instr.get("name", sym),
                market=instr.get("market", ""),
                industry=instr.get("industry", ""),
                quote=quote,
                history=history,
            )
            if item.smc_score < min_score:
                continue
            results.append(item)

        reverse = sort_order.lower() != "asc"
        _sort_screened_symbols(results, watch_map, sort_by, reverse)

        total_before_pagination = len(results)

        for i, r in enumerate(results, 1):
            r.rank = i

        if page is not None:
            # A page was requested: default the page size to ``limit`` so a
            # bare ``page`` parameter still paginates instead of returning
            # the full result set.
            size = page_size or limit
            offset = (page - 1) * size
            results = results[offset : offset + size]

        paginated_results = results[:limit] if page is None else results

        pagination_info = {
            "total": total_before_pagination,
            "page": page or 1,
            "page_size": page_size or limit,
            "total_pages": (total_before_pagination + (page_size or limit) - 1) // (page_size or limit)
            if page is not None
            else 1,
        }

        return paginated_results, pagination_info

    async def screen_with_filters(
        self,
        instruments: list[dict[str, Any]],
        market_watch: list[dict[str, Any]],
        filters: list[dict[str, Any]] | None = None,
        filter_logic: str = "and",
        sort_by: str = "smc_score",
        sort_order: str = "desc",
        limit: int = 100,
        min_score: float = 0.0,
        market: str | None = None,
        include_details: bool = False,
        page: int | None = None,
        page_size: int | None = None,
    ) -> tuple[list[ScreenedSymbol], dict[str, Any]]:
        """Run the pipeline with dynamic filter criteria on real data."""
        watch_map: dict[str, dict[str, Any]] = {}
        for w_item in market_watch:
            watch_map[w_item.get("symbol", "")] = w_item

        all_scored: list[ScreenedSymbol] = []
        for instr in instruments:
            sym = instr.get("symbol", "")
            if market and instr.get("market") != market:
                continue
            w = watch_map.get(sym)
            if not w:
                continue

            quote, history = await self._prebuild(w)
            if _number(quote.get("price_close")) <= 0:
                continue

            item = self._pipeline.run(
                symbol=sym,
                name=instr.get("name", sym),
                market=instr.get("market", ""),
                industry=instr.get("industry", ""),
                quote=quote,
                history=history,
            )
            if item.smc_score < min_score:
                continue

            # Populate details BEFORE filtering so filters can use pe_ratio, eps, etc.
            if include_details:
                for real_field in (
                    "pe_ratio",
                    "eps",
                    "market_value",
                    "trade_count",
                    "price_change_value",
                    "price_first",
                    "price_yesterday",
                    "price_min",
                    "price_max",
                    "shares_count",
                ):
                    number = _parse_numeric(w.get(real_field))
                    if number is not None:
                        item.details[real_field] = number

            if filters and not self._apply_filter(item, w, filters, filter_logic):
                continue

            all_scored.append(item)

        reverse = sort_order.lower() != "asc"
        _sort_screened_symbols(all_scored, watch_map, sort_by, reverse)

        for i, r in enumerate(all_scored, 1):
            r.rank = i

        total_before_pagination = len(all_scored)

        if page is not None:
            size = page_size or limit
            offset = (page - 1) * size
            paginated = all_scored[offset : offset + size]
        else:
            paginated = all_scored[:limit]

        # Compute stats from ALL scored results, not just the paginated subset
        stats = self._compute_stats(all_scored, all_scored, market_watch)
        stats["total"] = total_before_pagination
        stats["page"] = page or 1
        stats["page_size"] = page_size or limit
        stats["total_pages"] = (
            (total_before_pagination + (page_size or limit) - 1) // (page_size or limit) if page is not None else 1
        )

        return paginated, stats

    def _compute_stats(
        self,
        results: list[ScreenedSymbol],
        all_scored: list[ScreenedSymbol],
        market_watch: list[dict[str, Any]],
    ) -> dict[str, Any]:
        total = len(results)
        if total == 0:
            return {
                "total": 0,
                "avg_smc": 0.0,
                "avg_liquidity": 0.0,
                "avg_power": 0.0,
                "avg_change_pct": 0.0,
                "high_score_count": 0,
                "phase_distribution": {},
                "top_industry": "",
                "top_industry_count": 0,
            }

        avg_smc = sum(r.smc_score for r in results) / total
        avg_liq = sum(r.liquidity_score for r in results) / total
        avg_pow = sum(r.power_score for r in results) / total
        avg_chg = sum(r.change_pct for r in results) / total
        high_score = sum(1 for r in results if r.smc_score >= 0.6)

        phases: dict[str, int] = {}
        for r in results:
            phases[r.phase] = phases.get(r.phase, 0) + 1

        industries: dict[str, int] = {}
        for r in results:
            if r.industry:
                industries[r.industry] = industries.get(r.industry, 0) + 1
        top_ind = max(industries, key=lambda k: industries[k]) if industries else ""
        top_ind_count = industries.get(top_ind, 0)

        return {
            "total": total,
            "avg_smc": round(avg_smc, 4),
            "avg_liquidity": round(avg_liq, 4),
            "avg_power": round(avg_pow, 4),
            "avg_change_pct": round(avg_chg, 4),
            "high_score_count": high_score,
            "phase_distribution": phases,
            "top_industry": top_ind,
            "top_industry_count": top_ind_count,
        }

    @staticmethod
    def _apply_filter(
        item: ScreenedSymbol,
        watch: dict[str, Any],
        filters: list[dict[str, Any]],
        logic: str,
    ) -> bool:
        """Apply a list of dynamic filters to a single screened symbol.

        Supports numeric (gte, lte, gt, lt, eq, neq, between) and string
        (eq, neq, contains, in, not_in) operators. Numeric values tolerate
        strings with commas and percent signs.
        """
        results: list[bool] = []
        numeric_ops = {"gte", "lte", "gt", "lt", "eq", "neq", "between"}

        for f in filters:
            if not isinstance(f, dict) or not isinstance(f.get("field"), str) or not isinstance(f.get("operator", "gte"), str):
                results.append(False)
                continue
            field = f.get("field", "")
            operator = f.get("operator", "gte")
            value = f.get("value")
            value_to = f.get("value_to")
            if value is None or value == "" or value == []:
                results.append(False)
                continue

            item_val = _get_filter_value(item, watch, field)
            if item_val is None:
                # Missing data: the only matching operators are is_null / is_not_null,
                # which are not currently supported, so fail this filter.
                results.append(False)
                continue

            # String operators always compare as strings
            if operator in {"contains", "in", "not_in"} or (
                operator in {"eq", "neq"} and isinstance(item_val, str) and _parse_numeric(item_val) is None
            ):
                item_str = str(item_val).lower()
                if operator == "eq":
                    results.append(item_str == str(value).lower())
                elif operator == "neq":
                    results.append(item_str != str(value).lower())
                elif operator == "contains":
                    results.append(str(value).lower() in item_str)
                elif operator == "in":
                    values_list = [str(v).lower() for v in (value if isinstance(value, list) else [value])]
                    results.append(item_str in values_list)
                elif operator == "not_in":
                    values_list = [str(v).lower() for v in (value if isinstance(value, list) else [value])]
                    results.append(item_str not in values_list)
                else:
                    results.append(False)
                continue

            # Numeric operators: attempt to coerce both sides to float
            item_num = _parse_numeric(item_val)
            val_num = _parse_numeric(value) if value is not None else None
            val_to_num = _parse_numeric(value_to) if value_to is not None else None

            if item_num is None:
                results.append(False)
                continue

            if operator in numeric_ops:
                if operator == "between":
                    if val_num is None or val_to_num is None:
                        results.append(False)
                    else:
                        results.append(val_num <= item_num <= val_to_num)
                elif val_num is None:
                    results.append(False)
                elif operator == "gte":
                    results.append(item_num >= val_num)
                elif operator == "lte":
                    results.append(item_num <= val_num)
                elif operator == "gt":
                    results.append(item_num > val_num)
                elif operator == "lt":
                    results.append(item_num < val_num)
                elif operator == "eq":
                    results.append(item_num == val_num)
                elif operator == "neq":
                    results.append(item_num != val_num)
                else:
                    results.append(True)
            else:
                # Unknown operator; fail closed
                results.append(False)

        if not results:
            return True
        return any(results) if logic == "or" else all(results)

    def screen_by_symbol(
        self,
        instruments: list[dict[str, Any]],
        market_watch: list[dict[str, Any]],
        symbol: str,
    ) -> ScreenedSymbol | None:
        """Run the pipeline for a single symbol (sync mode, no async history fetch).

        Note: This method does NOT fetch history, so analysis quality is limited.
        For full analysis, use screen() or screen_with_filters() which fetch real history.
        """
        instr = next((i for i in instruments if i.get("symbol") == symbol), None)
        if not instr:
            return None
        w = next((mw for mw in market_watch if mw.get("symbol") == symbol), None)
        if not w or not _usable_snapshot(w):
            return None

        raw = w.get("_snapshot") or w
        quote = build_real_quote_from_snapshot(raw)
        # Try to get cached history if available
        ins_id = str(raw["ins_id"]) if raw.get("ins_id") else None
        history = self._prebuilt_cache.get(self._history_cache_key(symbol, ins_id)) or []
        return self._pipeline.run(
            symbol=symbol,
            name=instr.get("name", symbol),
            market=instr.get("market", ""),
            industry=instr.get("industry", ""),
            quote=quote,
            history=history,
        )
