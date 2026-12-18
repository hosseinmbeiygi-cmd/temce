"""Quant Signal Orchestrator — ties the entire signal pipeline together.

Flow:
  1. MultiMarketSignalEngine  → rule-based signals
  2. MLSignalConnector        → ML predictions per signal
  3. SignalVotingSystem       → combine rule + ML votes
  4. ConfidenceScorer         → calibrated confidence per signal
  5. CrossMarketCorrelator    → cross-market correlation signals
  6. Filter by confidence threshold

This is the single entry-point for generating high-quality, multi-market
trading signals with calibrated confidence targeting >70% accuracy.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
from datetime import UTC, datetime, timedelta
from typing import Any

from core.database import SQLAlchemyError, text
from core.db_utils import safe_row_float
from core.indicators import compute_data_quality_score
from core.logging import get_logger

logger = get_logger(__name__)

LEGAL_DISCLAIMER_FA = (
    "این سیگنال صرفاً جنبه اطلاع‌رسانی و آموزشی دارد و توصیه خرید/فروش نیست. "
    "مسئولیت هرگونه تصمیم معاملاتی با کاربر است."
)


# ── Output Data Structures ────────────────────────────────────────────────────


@dataclass
class EnrichedSignal:
    """A signal that has gone through the full pipeline: rule + ML + voting + confidence + decision."""

    # Original fields
    symbol: str
    name: str
    market: str
    direction: str
    timeframe: str
    entry_zone: str
    stop_loss: str
    targets: str
    risk_reward: str
    position_sizing: str
    confirmation_condition: str
    reason: str
    invalidation: str
    trailing_stop: str
    price: float
    change_pct: float

    # Scoring fields
    rule_score: float           # 0-100 from technical analysis
    ml_score: float             # 0-1 from ML ensemble
    boosted_score: float        # 0-100 combined
    ml_influence_pct: float     # how much ML contributed

    # Confidence fields
    confidence: float           # 0-1 calibrated
    calibration_level: str      # low / medium / high / very_high
    confidence_factors: dict[str, float] = field(default_factory=dict)
    confidence_notes: list[str] = field(default_factory=list)

    # Probability calibration fields (from ProbabilityCalibrator)
    calibrated_probability: float = 0.0  # 0-1 calibrated win probability
    calibration_version: str = ""       # version of calibration model used
    calibration_method: str = ""        # bucket / platt / isotonic / none

    # Decision engine fields (from SignalDecisionEngine)
    decision_verdict: str = ""          # release / watchlist / reject
    decision_grade: str = ""            # A+ / A / B / WATCHLIST / REJECT
    effective_threshold: float = 0.55   # dynamic threshold used
    net_expectancy_r: float = 0.0       # net expectancy in R-multiples
    gate_results: list[dict[str, Any]] = field(default_factory=list)

    # Voting fields
    vote_strategy: str = ""     # weighted / unanimous / ml_override / rule_only
    vote_direction_scores: dict[str, float] = field(default_factory=dict)

    # Source info
    source: str = ""
    created_at: str = ""
    # Only a server-side producer can confirm a closed candle.  The default is
    # deliberately pending so live/incomplete bars cannot become definitive.
    bar_confirmed: bool = False
    bar_close_at: str | None = None
    execution_status: str | None = None
    session_profile: str = "tse_equity"

    # Legal disclaimer (P1-4: mandatory in all signal outputs)
    legal_disclaimer: str = LEGAL_DISCLAIMER_FA

    def to_dict(self) -> dict[str, Any]:
        from services.signal_lifecycle import (
            confirmation_status,
            is_definitive_signal,
            is_execution_allowed,
            is_released_decision,
        )

        lifecycle_confirmed = is_definitive_signal(
            self.direction, self.bar_confirmed, self.bar_close_at
        )
        execution_allowed = is_execution_allowed(self.direction, self.execution_status)
        decision_released = is_released_decision(self.direction, self.decision_verdict)
        actionable = lifecycle_confirmed and execution_allowed and decision_released
        blocked_verdict = (
            "pending_confirmation"
            if not lifecycle_confirmed
            else ("decision_blocked" if not decision_released and execution_allowed else "execution_blocked")
        )
        blocked_grade = "PENDING" if not lifecycle_confirmed else "BLOCKED"
        return {
            "symbol": self.symbol,
            "name": self.name,
            "market": self.market,
            "direction": self.direction,
            "timeframe": self.timeframe,
            "entry_zone": self.entry_zone,
            "stop_loss": self.stop_loss,
            "targets": self.targets,
            "risk_reward": self.risk_reward,
            "position_sizing": self.position_sizing,
            "confirmation_condition": self.confirmation_condition,
            "reason": self.reason,
            "invalidation": self.invalidation,
            "trailing_stop": self.trailing_stop,
            "price": self.price,
            "change_pct": self.change_pct,
            "rule_score": self.rule_score,
            "ml_score": self.ml_score,
            "boosted_score": self.boosted_score,
            "ml_influence_pct": self.ml_influence_pct,
            "confidence": self.confidence,
            "calibration_level": self.calibration_level,
            "confidence_factors": self.confidence_factors,
            "confidence_notes": self.confidence_notes,
            "calibrated_probability": round(self.calibrated_probability, 3),
            "calibration_version": self.calibration_version,
            "calibration_method": self.calibration_method,
            "decision_verdict": (
                blocked_verdict
                if self.direction in {"buy", "sell"} and not actionable
                else self.decision_verdict
            ),
            "decision_grade": (
                blocked_grade
                if self.direction in {"buy", "sell"} and not actionable
                else self.decision_grade
            ),
            "effective_threshold": self.effective_threshold,
            "net_expectancy_r": round(self.net_expectancy_r, 4),
            "gate_results": self.gate_results,
            "vote_strategy": self.vote_strategy,
            "vote_direction_scores": self.vote_direction_scores,
            "source": self.source,
            "created_at": self.created_at,
            "bar_confirmed": self.bar_confirmed,
            "bar_close_at": self.bar_close_at,
            "execution_status": self.execution_status,
            "confirmation_status": confirmation_status(
                self.bar_confirmed, self.bar_close_at
            ),
            "is_actionable": actionable,
            "legal_disclaimer": self.legal_disclaimer,
        }


@dataclass
class OrchestratorReport:
    """Full report from one orchestrator run."""

    signals: list[EnrichedSignal]
    summary: dict[str, Any]
    generation_reports: list[dict[str, Any]]
    accuracy_snapshot: dict[str, float] | None = None
    cross_market_signals: list[dict[str, Any]] = field(default_factory=list)
    retrain_reports: list[dict[str, Any]] = field(default_factory=list)
    generated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "signals": [s.to_dict() for s in self.signals],
            "summary": self.summary,
            "reports": self.generation_reports,
            # مصرف‌کننده‌ها (کران/داشبورد) روی این کلید `.get("overall")` می‌زنند،
            # پس هرگز `None` سریال نمی‌شود؛ نبودِ عکس لحظه‌ای یعنی «داده‌ای نیست».
            "accuracy": self.accuracy_snapshot or {},
            "cross_market": self.cross_market_signals,
            "retrain": self.retrain_reports,
            "generated_at": self.generated_at,
        }


# ── Cross-Market Correlator ───────────────────────────────────────────────────


class CrossMarketCorrelator:
    """Detects cross-market signals and correlations using **real market prices**.

    Instead of counting generated signals, this correlator fetches actual
    price data for:
      - **Stock Index**: TSE total index (شاخص کل) from ``brsapi_index_values``
      - **Gold**: gold coin price (سکه طلا) from ``brsapi_gold_coin_prices``
      - **Currency**: USD/IRR rate from ``brsapi_currency_prices``
      - **Crypto**: BTC/USD price from ``brsapi_crypto_prices``
      - **Commodity**: XAUUSD from ``brsapi_gold_currency_pro_prices``

    Market regime rules:
      Gold ↑ + Index ↓  → Risk-Off  (defensive)
      Gold ↓ + Index ↑  → Risk-On   (aggressive)
      Gold ↑ + Crypto ↑ → Inflation-Hedge
      Commodity ↑ + Cur ↓ → Import-Inflation (CAUTION)
      All ↓ → Systemic-Risk (CASH)
    """

    # ── Symbol lookup keys in each price table ─────────────────────────────
    _SYMBOL_KEYS: dict[str, dict[str, Any]] = {
        "stock": {
            "table": "brsapi_index_values",
            "symbol_filter": None,  # no symbol column; uses name
            "name_filter": "شاخص کل",
            "price_col": "index_value",
            "change_col": "index_change_pct",
            "is_index": True,
        },
        "gold": {
            "table": "brsapi_gold_coin_prices",
            "symbol_filter": "گلد",
            "name_filter": None,
            "price_col": "price",
            "change_col": "change_percent",
            "is_index": False,
        },
        "currency": {
            "table": "brsapi_currency_prices",
            "symbol_filter": "USD_IRR",
            "name_filter": None,
            "price_col": "price",
            "change_col": "change_percent",
            "is_index": False,
        },
        "crypto": {
            "table": "brsapi_crypto_prices",
            "symbol_filter": "BTC",
            "name_filter": None,
            "price_col": "price_usd",
            "change_col": "change_percent",
            "is_index": False,
        },
        "commodity": {
            "table": "brsapi_gold_currency_pro_prices",
            "symbol_filter": "XAUUSD",
            "name_filter": None,
            "price_col": "price",
            "change_col": "change_percent",
            "is_index": False,
        },
    }

    # ── History tables for multi-period change ────────────────────────────
    _HISTORY_TABLES: dict[str, str] = {
        "stock": "brsapi_index_values",
        "gold": "brsapi_gold_coin_history",
        "currency": "brsapi_gold_currency_pro_daily_history",
        "crypto": "brsapi_gold_currency_pro_daily_history",
        "commodity": "brsapi_gold_currency_pro_daily_history",
    }

    # ── Column name for price in each history table (not all use price_close) ──
    _HISTORY_PRICE_COL: dict[str, str] = {
        "stock": "index_value",
        "gold": "price_close",
        "currency": "price_close",
        "crypto": "price_close",
        "commodity": "price_close",
    }

    # ── Regime threshold constants ────────────────────────────────────────
    _BULLISH_THRESHOLD = 0.5   # ≥ +0.5% → bullish
    _BEARISH_THRESHOLD = -0.3  # ≤ -0.3% → bearish
    _STRONG_TREND = 1.5        # ≥ +1.5% or ≤ -1.5% → strong

    @classmethod
    async def analyze(
        cls,
        signals: list[EnrichedSignal] | None = None,
    ) -> list[dict[str, Any]]:
        """Analyze cross-market dynamics using **real market prices** from the DB.

        Falls back to signal-count-based analysis when DB is unavailable.
        """
        real_market_data = await cls._fetch_all_market_prices()

        if real_market_data:
            return cls._analyze_market_regime(real_market_data)

        # Fallback: use signal-based analysis
        if signals:
            return cls._analyze_signals_only(signals)

        return []

    # ── Real-Data Analysis ─────────────────────────────────────────────────

    @classmethod
    async def _fetch_all_market_prices(cls) -> dict[str, dict[str, Any]]:
        """Fetch real price data for all markets in parallel."""

        from core.database import async_session_factory

        if async_session_factory is None:
            return {}

        result: dict[str, dict[str, Any]] = {}

        async with async_session_factory() as session:
            for market, cfg in cls._SYMBOL_KEYS.items():
                try:
                    where_clause: str
                    params: dict[str, Any] = {}

                    if cfg.get("name_filter"):
                        # Index table: filter by name column
                        where_clause = "WHERE name = :name_filter"
                        params["name_filter"] = cfg["name_filter"]
                    elif cfg.get("symbol_filter"):
                        where_clause = "WHERE symbol = :sym_filter"
                        params["sym_filter"] = cfg["symbol_filter"]
                    else:
                        where_clause = ""

                    price_col = cfg["price_col"]
                    change_col = cfg.get("change_col", price_col)

                    r = await session.execute(text(f"""
                        SELECT {price_col}, {change_col}
                        FROM {cfg['table']}
                        {where_clause}
                        ORDER BY date DESC, fetched_at DESC
                        LIMIT 1
                    """), params)
                    row = r.fetchone()

                    if row and row[0] is not None and row[0] > 0:
                        current_price = float(row[0])
                        change_pct = float(row[1]) if row[1] is not None else None

                        # Fetch multi-period returns from history table
                        history_changes = await cls._fetch_price_changes(
                            session, market, cfg,
                        )

                        result[market] = {
                            "price": current_price,
                            "change_pct_1d": change_pct,
                            **history_changes,
                        }
                except Exception as e:
                    logger.debug("CrossMarketCorrelator: failed to fetch %s: %s", market, e)
                    continue

        return result

    @classmethod
    async def _fetch_price_changes(
        cls,
        session: Any,
        market: str,
        cfg: dict[str, Any],
    ) -> dict[str, float]:
        """Compute 5-day and 20-day price changes from history tables."""

        history_table = cls._HISTORY_TABLES.get(market)
        if not history_table:
            return {}
        hist_price_col = cls._HISTORY_PRICE_COL.get(market, "price_close")

        try:
            # Fetch last ~21 close prices
            if cfg.get("is_index"):
                # Index history: filtered by name, uses index_value column
                r = await session.execute(text(f"""
                    SELECT {hist_price_col}
                    FROM {history_table}
                    WHERE name = :name_filter
                      AND {hist_price_col} > 0
                    ORDER BY date DESC
                    LIMIT 21
                """), {"name_filter": cfg["name_filter"]})
            else:
                symbol = cfg.get("symbol_filter", "")
                r = await session.execute(text(f"""
                    SELECT {hist_price_col}
                    FROM {history_table}
                    WHERE symbol = :symbol
                      AND {hist_price_col} > 0
                    ORDER BY date DESC
                    LIMIT 21
                """), {"symbol": symbol})

            rows = r.fetchall()
            prices = [float(row[0]) for row in rows if row[0]]

            changes: dict[str, float] = {}
            if len(prices) >= 2:
                changes["change_pct_5d"] = round(
                    (prices[0] - prices[min(4, len(prices) - 1)]) / prices[min(4, len(prices) - 1)] * 100, 2
                ) if len(prices) >= 5 else round(
                    (prices[0] - prices[-1]) / prices[-1] * 100, 2
                )
            if len(prices) >= 21:
                changes["change_pct_20d"] = round(
                    (prices[0] - prices[-1]) / prices[-1] * 100, 2
                )
            return changes
        except (SQLAlchemyError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
            logger.warning("price-change history unavailable for market %s: %s", market, exc)
            return {}

    @classmethod
    def _analyze_market_regime(
        cls, market_data: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Derive market regimes and cross-market signals from real prices."""
        result: list[dict[str, Any]] = []

        # Determine bias for each market based on 1d change + 5d trend
        def _regime_bias(data: dict[str, Any] | None) -> dict[str, Any]:
            if not data:
                return {"bias": "unknown", "change_pct": 0, "price": 0, "signal_count": 0}
            change_1d = data.get("change_pct_1d") or 0
            change_5d = data.get("change_pct_5d") or change_1d

            # Weighted: 70% 1d + 30% 5d for composite view
            composite = change_1d * 0.7 + change_5d * 0.3

            if composite >= cls._BULLISH_THRESHOLD:
                strength = "strong" if composite >= cls._STRONG_TREND else "moderate"
                return {
                    "bias": "bullish",
                    "change_pct": round(change_1d, 2),
                    "change_5d": round(change_5d, 2),
                    "strength": strength,
                    "price": data.get("price", 0),
                }
            elif composite <= cls._BEARISH_THRESHOLD:
                strength = "strong" if composite <= -cls._STRONG_TREND else "moderate"
                return {
                    "bias": "bearish",
                    "change_pct": round(change_1d, 2),
                    "change_5d": round(change_5d, 2),
                    "strength": strength,
                    "price": data.get("price", 0),
                }
            return {
                "bias": "neutral",
                "change_pct": round(change_1d, 2),
                "change_5d": round(change_5d, 2),
                "strength": "weak",
                "price": data.get("price", 0),
            }

        gold_bias = _regime_bias(market_data.get("gold"))
        stock_bias = _regime_bias(market_data.get("stock"))
        crypto_bias = _regime_bias(market_data.get("crypto"))
        currency_bias = _regime_bias(market_data.get("currency"))
        commodity_bias = _regime_bias(market_data.get("commodity"))

        def _signal_description(
            en_name: str, fa_name: str, direction: str,
            reason: str, strength: float,
        ) -> dict[str, Any]:
            return {
                "name": en_name,
                "signal": direction.upper(),
                "description": reason,
                "strength": strength,
                "source": "real_price",
            }

        # 1. Gold vs Index (risk-off / risk-on) — the classic pair
        if gold_bias["bias"] == "bullish" and stock_bias["bias"] == "bearish":
            result.append(_signal_description(
                "Risk-Off", "سناریوی ریسک‌گریزی", "DEFENSIVE",
                f"طلا ↑ ({gold_bias['change_pct']:+.1f}%) + شاخص ↓ ({stock_bias['change_pct']:+.1f}%) — بازار ریسک‌گریز. "
                "پوزیشن‌های دفاعی (طلا، دلار، اوراق) را افزایش دهید.",
                strength=0.80 if gold_bias["strength"] == "strong" or stock_bias["strength"] == "strong" else 0.65,
            ))
        elif gold_bias["bias"] == "bearish" and stock_bias["bias"] == "bullish":
            result.append(_signal_description(
                "Risk-On", "سناریوی ریسک‌پذیری", "AGGRESSIVE",
                f"طلا ↓ ({gold_bias['change_pct']:+.1f}%) + شاخص ↑ ({stock_bias['change_pct']:+.1f}%) — بازار ریسک‌پذیر. "
                "پوزیشن‌های تهاجمی (سهام رشد، کریپتو) را افزایش دهید.",
                strength=0.80 if stock_bias["strength"] == "strong" else 0.65,
            ))

        # 2. Gold + Crypto both up → inflation hedge mode
        if gold_bias["bias"] == "bullish" and crypto_bias["bias"] == "bullish":
            result.append(_signal_description(
                "Inflation-Hedge", "پوشش تورمی", "HEDGE",
                f"طلا ↑ ({gold_bias['change_pct']:+.1f}%) + بیت‌کوین ↑ ({crypto_bias['change_pct']:+.1f}%) — "
                "دارایی‌های ضدتورمی در مدار صعودی. افزایش تخصیص به طلا و کریپتو.",
                strength=0.70,
            ))

        # 3. Commodity ↑ + Currency (USD/IRR) ↑ → import inflation
        if commodity_bias["bias"] == "bullish" and currency_bias["bias"] == "bullish":
            # USD/IRR ↑ = ریال تضعیف شده = تورم وارداتی
            result.append(_signal_description(
                "Import-Inflation", "فشار تورمی وارداتی", "CAUTION",
                f"کالا ↑ ({commodity_bias['change_pct']:+.1f}%) + دلار ↑ ({currency_bias['change_pct']:+.1f}%) — "
                "فشار تورمی وارداتی. احتیاط در سهام مصرفی و افزایش پوزیشن‌های دلاری.",
                strength=0.65,
            ))

        # 4. All markets bearish → systemic risk
        all_bearish = all(
            b["bias"] == "bearish"
            for b in [gold_bias, stock_bias, crypto_bias, currency_bias, commodity_bias]
            if b["bias"] != "unknown"
        )
        bearish_count = sum(
            1 for b in [gold_bias, stock_bias, crypto_bias, currency_bias, commodity_bias]
            if b["bias"] == "bearish"
        )
        if all_bearish and bearish_count >= 4:
            result.append(_signal_description(
                "Systemic-Risk", "ریسک سیستمی", "CASH",
                "همه بازارها نزولی — افزایش نقدینگی و کاهش پوزیشن‌های باز.",
                strength=0.90,
            ))

        # 5. Strong gold rally on its own → safe-haven demand
        if gold_bias["bias"] == "bullish" and gold_bias["strength"] == "strong" \
                and stock_bias.get("bias") != "bearish":
            result.append(_signal_description(
                "Safe-Haven", "پناهگاه امن", "DEFENSIVE",
                f"طلا ↑ قوی ({gold_bias['change_pct']:+.1f}%) — تقاضای پناهگاه امن. "
                "کاهش وزن سهام و افزایش طلا/دلار.",
                strength=0.60,
            ))

        # 6. Gold + Currency both up → stagflation warning
        if gold_bias["bias"] == "bullish" and currency_bias["bias"] == "bullish" \
                and stock_bias["bias"] == "bearish":
            result.append(_signal_description(
                "Stagflation", "رکود تورمی", "CAUTION",
                f"طلا ↑ ({gold_bias['change_pct']:+.1f}%) + دلار ↑ ({currency_bias['change_pct']:+.1f}%) + شاخص ↓ "
                f"({stock_bias['change_pct']:+.1f}%) — نشانه‌های رکود تورمی. استراتژی تدافعی.",
                strength=0.85,
            ))

        # Always add the market regime summary
        result.append({
            "name": "Market-Regime",
            "signal": "INFO",
            "description": "خلاصه رژیم بازار بر اساس قیمت‌های واقعی",
            "strength": 0.0,
            "source": "real_price",
            "markets": {
                "stock": stock_bias,
                "gold": gold_bias,
                "crypto": crypto_bias,
                "currency": currency_bias,
                "commodity": commodity_bias,
            },
        })

        return result

    # ── Signal-Only Fallback (original logic) ─────────────────────────────

    @staticmethod
    def _analyze_signals_only(
        signals: list[EnrichedSignal],
    ) -> list[dict[str, Any]]:
        """Original signal-count-based analysis as fallback."""
        result: list[dict[str, Any]] = []

        by_market: dict[str, list[EnrichedSignal]] = {}
        for s in signals:
            by_market.setdefault(s.market, []).append(s)

        def _market_bias(market_sigs: list[EnrichedSignal]) -> dict[str, Any]:
            buy_count = sum(1 for s in market_sigs if s.direction == "buy")
            sell_count = sum(1 for s in market_sigs if s.direction == "sell")
            total = max(len(market_sigs), 1)
            buy_pct = round(buy_count / total * 100, 1)
            sell_pct = round(sell_count / total * 100, 1)
            if buy_pct > sell_pct + 15:
                return {"bias": "bullish", "buy_pct": buy_pct, "sell_pct": sell_pct, "total": len(market_sigs)}
            elif sell_pct > buy_pct + 15:
                return {"bias": "bearish", "buy_pct": buy_pct, "sell_pct": sell_pct, "total": len(market_sigs)}
            return {"bias": "neutral", "buy_pct": buy_pct, "sell_pct": sell_pct, "total": len(market_sigs)}

        gold_bias = _market_bias(by_market.get("gold", []))
        stock_bias = _market_bias(by_market.get("stock", []))
        crypto_bias = _market_bias(by_market.get("crypto", []))
        currency_bias = _market_bias(by_market.get("currency", []))
        commodity_bias = _market_bias(by_market.get("commodity", []))

        if gold_bias["bias"] == "bullish" and stock_bias["bias"] == "bearish":
            result.append({
                "name": "Risk-Off", "signal": "DEFENSIVE", "source": "signal_count",
                "description": "طلا ↑ + سهام ↓ — بازار ریسک‌گریز.", "strength": 0.8,
            })
        elif gold_bias["bias"] == "bearish" and stock_bias["bias"] == "bullish":
            result.append({
                "name": "Risk-On", "signal": "AGGRESSIVE", "source": "signal_count",
                "description": "طلا ↓ + سهام ↑ — بازار ریسک‌پذیر.", "strength": 0.8,
            })
        if gold_bias["bias"] == "bullish" and crypto_bias["bias"] == "bullish":
            result.append({
                "name": "Inflation-Hedge", "signal": "HEDGE", "source": "signal_count",
                "description": "طلا ↑ + رمزارز ↑ — پوشش تورمی.", "strength": 0.7,
            })
        if commodity_bias["bias"] == "bullish" and currency_bias["bias"] == "bearish":
            result.append({
                "name": "Import-Inflation", "signal": "CAUTION", "source": "signal_count",
                "description": "کالا ↑ + ارز ↓ — فشار تورمی وارداتی.", "strength": 0.65,
            })
        all_bearish = all(
            b["bias"] == "bearish" for b in [gold_bias, stock_bias, crypto_bias, currency_bias, commodity_bias]
            if b["total"] > 0
        )
        if all_bearish and len([b for b in [gold_bias, stock_bias, crypto_bias, currency_bias, commodity_bias] if b["total"] > 0]) >= 3:
            result.append({
                "name": "Systemic-Risk", "signal": "CASH", "source": "signal_count",
                "description": "همه بازارها نزولی — ریسک سیستمی.", "strength": 0.9,
            })

        result.append({
            "name": "Market-Biases", "signal": "INFO", "source": "signal_count",
            "description": "خلاصه وضعیت بازارها بر اساس سیگنال‌ها", "strength": 0.0,
            "biases": {
                "stock": stock_bias, "gold": gold_bias, "crypto": crypto_bias,
                "currency": currency_bias, "commodity": commodity_bias,
            },
        })
        return result


# ── Orchestrator ──────────────────────────────────────────────────────────────


class QuantSignalOrchestrator:
    """Single entry-point for the full quant signal pipeline.

    Usage:
        orchestrator = QuantSignalOrchestrator()
        report = await orchestrator.generate(
            market_filter="all",
            min_confidence=0.4,
            use_ml=True,
        )
        # report.to_dict() → JSON-ready output
    """

    def __init__(self, session: Any = None) -> None:
        self._session = session

    async def generate(
        self,
        market_filter: str = "all",
        timeframe_filter: str = "all",
        signal_filter: str = "all",
        min_strength: float = 0.0,
        min_confidence: float = 0.40,
        limit: int = 100,
        use_ml: bool = True,
        use_voting: bool = True,
        use_confidence_calibration: bool = True,
        use_probability_calibration: bool = True,
        use_decision_engine: bool = True,
        enforce_circuit_breaker: bool = True,
    ) -> OrchestratorReport:
        """Run the full signal pipeline and return enriched, confidence-calibrated signals.

        Before generating signals, verifies the normal pipeline gates.  Signal
        storage and calibration tables are migration-owned; this request path
        never mutates the database schema.
        """
        # ── Ensure required tables exist (fix #8: cold-start table checks) ──
        await self._ensure_db_tables()

        # SIG-16: every production signal path, including the scheduler, must
        # consult the rolling-accuracy breaker before touching the signal
        # engine.  The API endpoint used to have its own (stale) integration
        # note, while direct callers could still generate and persist signals.
        if enforce_circuit_breaker:
            circuit_breaker = await self._evaluate_signal_circuit_breaker()
            if circuit_breaker["tripped"]:
                return self._circuit_breaker_report(
                    circuit_breaker,
                    market_filter=market_filter,
                    timeframe_filter=timeframe_filter,
                    signal_filter=signal_filter,
                    min_strength=min_strength,
                    min_confidence=min_confidence,
                    use_ml=use_ml,
                    use_voting=use_voting,
                    use_probability_calibration=use_probability_calibration,
                    use_decision_engine=use_decision_engine,
                )

        from services.multi_market_signal_engine import MultiMarketSignalEngine

        engine = MultiMarketSignalEngine(session=self._session)

        # ── Stage 1: Generate rule-based signals ──
        _t0 = time.monotonic()
        raw_signals, gen_reports = await engine.generate_all(
            market_filter=market_filter,
            timeframe_filter=timeframe_filter,
            signal_filter=signal_filter,
            min_strength=min_strength,
            limit=limit * 10,  # Generate plenty; diversity filter will select per-market
        )
        logger.info("[pipeline] stage1 generate_all: %.2fs, %d raw signals", time.monotonic() - _t0, len(raw_signals))

        if not raw_signals:
            return OrchestratorReport(
                signals=[],
                summary={
                    "total_signals": 0, "buy_count": 0, "sell_count": 0, "hold_count": 0,
                    "avg_confidence": 0, "calibration_counts": {"very_high": 0, "high": 0, "medium": 0, "low": 0},
                    "markets": {},
                    "decision": {"released": 0, "watchlisted": 0, "rejected": 0, "grades": {}},
                    "filters": {
                        "market": market_filter, "timeframe": timeframe_filter,
                        "signal": signal_filter, "min_strength": min_strength,
                        "min_confidence": min_confidence,
                        "use_ml": use_ml, "use_voting": use_voting,
                        "use_probability_calibration": use_probability_calibration,
                        "use_decision_engine": use_decision_engine,
                    },
                },
                generation_reports=[r.to_dict() for r in gen_reports],
                generated_at=datetime.now(UTC).isoformat(),
            )

        # ── Stage 2: ML predictions ──
        ml_predictions: dict[str, dict[str, Any]] = {}
        _t1 = time.monotonic()
        if use_ml:
            ml_predictions = await self._get_ml_predictions(raw_signals)
        logger.info("[pipeline] stage2 ml: %.2fs, %d preds", time.monotonic() - _t1, len(ml_predictions))

        # ── Stage 3: Voting ──
        enriched: list[EnrichedSignal] = []
        _t2 = time.monotonic()
        if use_voting and use_ml:
            enriched = await self._apply_voting(raw_signals, ml_predictions)
        else:
            enriched = self._basic_enrich(raw_signals)
        logger.info("[pipeline] stage3 voting: %.2fs, %d enriched", time.monotonic() - _t2, len(enriched))

        # ── Stage 3.5: Probability calibration (calibrated win probabilities) ──
        _t3 = time.monotonic()
        if use_probability_calibration:
            enriched = await self._apply_probability_calibration(enriched)
        logger.info("[pipeline] stage3.5 prob-calib: %.2fs", time.monotonic() - _t3)

        # ── Stage 3.6: Candidate cap ──
        # The remaining stages (confidence calibration + 10-gate decision engine)
        # open a DB session per signal — running them on every raw candidate
        # (500+ for the dashboard) turns a request into a multi-minute job.
        # The final output only keeps `limit` signals anyway, so keep only the
        # strongest candidates here (diversity is re-applied downstream).
        if len(enriched) > 120:
            enriched.sort(key=lambda s: s.boosted_score, reverse=True)
            enriched = enriched[:120]
            logger.info("[pipeline] stage3.6 capped candidates to %d", len(enriched))

        # ── Stage 4: Confidence calibration (multi-factor confidence scoring) ──
        _t4 = time.monotonic()
        if use_confidence_calibration:
            enriched = await self._apply_confidence_calibration(enriched)
        logger.info("[pipeline] stage4 conf-calib: %.2fs", time.monotonic() - _t4)

        # ── Stage 4.5: Signal decision engine (10-gate pipeline) ──
        rejected: list[EnrichedSignal] = []
        _t5 = time.monotonic()
        if use_decision_engine:
            _hist_map: dict[str, dict[str, list[float]]] = {}
            try:
                _hist_map = await self._fetch_symbol_histories(raw_signals)
                _hist_lens = {
                    _s: len((_hist_map.get(_s, {}) or {}).get("closes", []) or [])
                    for _s in {_s2.symbol for _s2 in raw_signals}
                }
            except (SQLAlchemyError, OSError, ValueError, RuntimeError) as exc:
                logger.warning(
                    "history fetch failed; decision engine runs without history: %s",
                    exc,
                    exc_info=True,
                )
                _hist_lens = {}
            from jobs.market_hours import tehran_market_open_for_decision

            # One authoritative clock read per generation run. TSE decisions
            # fail closed when this returns None; non-TSE markets do not use
            # Tehran trading hours in Gate 10.
            _tehran_market_open = tehran_market_open_for_decision()
            _market_open_by_market = {
                "stock": _tehran_market_open,
                "tse": _tehran_market_open,
                "tse_stock": _tehran_market_open,
            }
            # A ``stock`` producer also contains ETFs/funds.  Load the
            # configured fund sessions once per run so each instrument can be
            # gated independently without repeated configuration parsing.
            try:
                from brsapi.fund_nav_schedule import load_fund_nav_sessions

                _fund_sessions = load_fund_nav_sessions()
            except Exception as exc:  # noqa: BLE001 — session resolution fails closed
                logger.warning("Fund session configuration unavailable: %s", exc)
                _fund_sessions = None
            enriched, rejected = await self._apply_signal_decision(
                enriched,
                _hist_lens,
                _hist_map,
                _market_open_by_market,
                _fund_sessions,
            )
        logger.info("[pipeline] stage4.5 decision: %.2fs, released=%d rejected=%d", time.monotonic() - _t5, len(enriched), len(rejected))

        # ── Stage 5: Cross-market correlation (only on released signals) ──
        _t6 = time.monotonic()
        cross_market = await CrossMarketCorrelator.analyze(enriched)
        logger.info("[pipeline] stage5 cross-market: %.2fs", time.monotonic() - _t6)

        # ── Stage 6: Filter by confidence ──
        enriched = [s for s in enriched if s.confidence >= min_confidence]

        # ── Stage 6.1: Per-market quota to ensure diversity ──
        market_quota = max(5, limit // 4)  # at least 5 per market, up to 25%
        by_market_enriched: dict[str, list[EnrichedSignal]] = {}
        for s in enriched:
            by_market_enriched.setdefault(s.market, []).append(s)
        diversified: list[EnrichedSignal] = []
        for _mkt, sigs in by_market_enriched.items():
            sigs.sort(key=lambda s: s.boosted_score, reverse=True)
            diversified.extend(sigs[:market_quota])
        enriched = diversified

        # Sort by boosted score descending
        enriched.sort(key=lambda s: s.boosted_score, reverse=True)
        enriched = enriched[:limit]

        # ── Stage 6.5: Persist to DB for future outcome evaluation ──
        # SIG-06: only persist "release" signals — watchlist signals are not
        # actionable and must not accumulate accuracy rows with no real outcome.
        _t7 = time.monotonic()
        await self._persist_pending_signals(
            [s for s in enriched if s.decision_verdict == "release"]
        )
        logger.info("[pipeline] stage6.5 persist: %.2fs", time.monotonic() - _t7)

        # ── Summary ──
        buy_count = sum(1 for s in enriched if s.direction == "buy")
        sell_count = sum(1 for s in enriched if s.direction == "sell")
        hold_count = sum(1 for s in enriched if s.direction in ("hold", "wait"))

        by_market: dict[str, dict[str, int]] = {}
        for s in enriched:
            m = s.market
            if m not in by_market:
                by_market[m] = {"buy": 0, "sell": 0, "hold": 0}
            if s.direction == "buy":
                by_market[m]["buy"] += 1
            elif s.direction == "sell":
                by_market[m]["sell"] += 1
            else:
                by_market[m]["hold"] += 1

        # Compute average confidence
        avg_confidence = (
            round(sum(s.confidence for s in enriched) / max(len(enriched), 1), 3)
            if enriched else 0.0
        )

        # Count by calibration level
        calibration_counts = {"very_high": 0, "high": 0, "medium": 0, "low": 0}
        for s in enriched:
            calibration_counts[s.calibration_level] = calibration_counts.get(s.calibration_level, 0) + 1

        # Decision stats
        released_count = sum(1 for s in enriched if s.decision_verdict == "release")
        watchlisted_count = sum(1 for s in enriched if s.decision_verdict == "watchlist")
        rejected_count = len(rejected) + sum(1 for s in enriched if s.decision_verdict == "reject")

        # Grade distribution
        grade_dist: dict[str, int] = {}
        all_signals = enriched + rejected
        for s in all_signals:
            g = s.decision_grade or "UNGRADED"
            grade_dist[g] = grade_dist.get(g, 0) + 1

        # ── Accuracy snapshot ──
        accuracy_snapshot = await self._get_accuracy_snapshot()

        # ── Stage 7: Record past outcomes + auto-retrain if accuracy low ──
        retrain_reports, fresh_accuracy = await self._record_outcomes_and_retrain(accuracy_snapshot)
        if fresh_accuracy:
            accuracy_snapshot = fresh_accuracy

        return OrchestratorReport(
            signals=enriched,
            summary={
                "total_signals": len(enriched),
                "buy_count": buy_count,
                "sell_count": sell_count,
                "hold_count": hold_count,
                "avg_confidence": avg_confidence,
                "calibration_counts": calibration_counts,
                "stock_ml_status": "research_only" if use_ml else "disabled",
                "markets": by_market,
                "decision": {
                    "released": released_count,
                    "watchlisted": watchlisted_count,
                    "rejected": rejected_count,
                    "grades": grade_dist,
                },
                "filters": {
                    "market": market_filter,
                    "timeframe": timeframe_filter,
                    "signal": signal_filter,
                    "min_strength": min_strength,
                    "min_confidence": min_confidence,
                    "use_ml": use_ml,
                    "use_voting": use_voting,
                    "use_probability_calibration": use_probability_calibration,
                    "use_decision_engine": use_decision_engine,
                },
            },
            generation_reports=[r.to_dict() for r in gen_reports],
            accuracy_snapshot=accuracy_snapshot,
            cross_market_signals=cross_market,
            retrain_reports=retrain_reports,
            generated_at=datetime.now(UTC).isoformat(),
        )

    @staticmethod
    async def _evaluate_signal_circuit_breaker() -> dict[str, Any]:
        """Return a JSON-safe breaker state; data/DB errors fail closed.

        Signal generation is an externally visible decision path. If the
        accuracy ledger cannot be read, producing a new directional signal
        would hide the monitoring failure, so the caller receives a tripped
        state with a non-sensitive error type instead.
        """
        try:
            from services.signal_circuit_breaker import evaluate_cached

            state = await evaluate_cached()
            return {
                "tripped": bool(state.tripped),
                "accuracy_pct": state.accuracy_pct,
                "sample_size": state.sample_size,
                "window_days": state.window_days,
                "threshold_pct": state.threshold_pct,
                "reason": state.reason,
                "evaluated_at": state.evaluated_at.isoformat(),
                "per_market": dict(state.per_market),
            }
        except Exception as exc:  # noqa: BLE001 — safety gate must fail closed
            logger.exception("Signal accuracy circuit-breaker evaluation failed")
            return {
                "tripped": True,
                "accuracy_pct": 0.0,
                "sample_size": 0,
                "window_days": 0,
                "threshold_pct": 0.0,
                "reason": "evaluation_failed",
                "error_type": type(exc).__name__,
                "per_market": {},
            }

    @staticmethod
    def _circuit_breaker_report(
        circuit_breaker: dict[str, Any],
        *,
        market_filter: str,
        timeframe_filter: str,
        signal_filter: str,
        min_strength: float,
        min_confidence: float,
        use_ml: bool,
        use_voting: bool,
        use_probability_calibration: bool,
        use_decision_engine: bool,
    ) -> OrchestratorReport:
        """Build a visible, non-actionable report when the breaker is open."""
        return OrchestratorReport(
            signals=[],
            summary={
                "total_signals": 0,
                "buy_count": 0,
                "sell_count": 0,
                "hold_count": 0,
                "avg_confidence": 0,
                "calibration_counts": {
                    "very_high": 0,
                    "high": 0,
                    "medium": 0,
                    "low": 0,
                },
                "markets": {},
                "decision": {"released": 0, "watchlisted": 0, "rejected": 0, "grades": {}},
                "circuit_breaker": circuit_breaker,
                "filters": {
                    "market": market_filter,
                    "timeframe": timeframe_filter,
                    "signal": signal_filter,
                    "min_strength": min_strength,
                    "min_confidence": min_confidence,
                    "use_ml": use_ml,
                    "use_voting": use_voting,
                    "use_probability_calibration": use_probability_calibration,
                    "use_decision_engine": use_decision_engine,
                },
            },
            generation_reports=[{
                "market": market_filter,
                "success": False,
                "signal_count": 0,
                "error": "signal_accuracy_circuit_breaker_open",
                "error_type": "circuit_breaker",
                "data_available": False,
            }],
            accuracy_snapshot={
                "circuit_breaker_accuracy_pct": circuit_breaker["accuracy_pct"],
                "circuit_breaker_sample_size": circuit_breaker["sample_size"],
            },
            generated_at=datetime.now(UTC).isoformat(),
        )

    # ── ML Predictions ──────────────────────────────────────────────────────

    async def _get_ml_predictions(
        self, signals: list[Any],
    ) -> dict[str, dict[str, Any]]:
        """Get eligible ML votes from real history; the stock candidate is research-only."""
        signals = [s for s in signals if s.market.lower() not in {"stock", "tse", "tse_stock"}]
        if not signals:
            return {}
        try:
            from services.signal_feature_pipeline import SignalFeaturePipeline

            connector = _get_ml_connector()
            pipeline = SignalFeaturePipeline()
            predictions: dict[str, dict[str, Any]] = {}

            # Fetch real historical data for all symbols at once
            history_map: dict[str, dict[str, list[float]]] = await self._fetch_symbol_histories(signals)

            seen: set[str] = set()
            for sig in signals:
                key = f"{sig.symbol}_{sig.market}"
                if key in seen:
                    continue
                seen.add(key)

                try:
                    # Use real historical data if available, otherwise skip ML
                    hist = history_map.get(sig.symbol, {})
                    closes = hist.get("closes", [])

                    if len(closes) < 5:
                        # Not enough history for meaningful ML — skip
                        continue

                    price_data = {
                        "closes": closes,
                        "highs": hist.get("highs", closes),
                        "lows": hist.get("lows", closes),
                        "volumes": hist.get("volumes", [1.0] * len(closes)),
                        "values": hist.get("values", closes),
                        "last_price": sig.price,
                    }
                    features = await pipeline.extract(
                        symbol=sig.symbol,
                        market=sig.market,
                        price_data=price_data,
                    )
                    pred = await connector.predict(features, sig.market, closes=closes)
                    if (pred.success and pred.value and pred.value.get("models_used")
                            and pred.value.get("is_heuristic") is not True):
                        predictions[key] = pred.value
                except Exception as e:
                    logger.debug("ML prediction skipped for %s: %s", key, e)

            return predictions
        except Exception as e:
            logger.warning("ML predictions failed: %s", e)
            return {}

    async def _fetch_symbol_histories(
        self, signals: list[Any],
    ) -> dict[str, dict[str, list[float]]]:
        """Fetch real historical OHLCV data for all symbols from the DB."""
        result: dict[str, dict[str, list[float]]] = {}
        try:
            from core.database import async_session_factory

            if async_session_factory is None:
                return result

            # Group symbols by market to use the right table
            symbols_by_market: dict[str, list[str]] = {}
            for sig in signals:
                symbols_by_market.setdefault(sig.market, []).append(sig.symbol)

            async with async_session_factory() as session:
                for market, syms in symbols_by_market.items():
                    unique_syms = list(set(syms))[:50]  # limit to 50 per market
                    if not unique_syms:
                        continue

                    # Choose the right table + column names per market.
                    # Stock tables use price_first/price_max/price_min;
                    # gold/crypto history tables use price_open/price_high/price_low.
                    # Unknown markets are skipped (no history table for them).
                    table_map = {
                        "stock": ("brsapi_historical_daily", "price_first, price_max, price_min", True),
                        "gold": ("brsapi_gold_coin_history", "price_open, price_high, price_low", False),
                        "crypto": ("brsapi_gold_currency_pro_daily_history", "price_open, price_high, price_low", False),
                    }
                    entry = table_map.get(market)
                    if entry is None:
                        continue
                    table, ohlc_cols, has_volume = entry
                    volume_col = ", h.trade_volume" if has_volume else ""
                    prefixed_ohlc_cols = ", ".join(
                        f"h.{column.strip()}" for column in ohlc_cols.split(",")
                    )

                    requested_values = ",".join(f"(:s{i})" for i in range(len(unique_syms)))
                    params = {
                        **{f"s{i}": s for i, s in enumerate(unique_syms)},
                        "history_limit": 60,
                    }

                    r = await session.execute(text(f"""
                        SELECT h.symbol, h.price_close, {prefixed_ohlc_cols}{volume_col}
                        FROM (VALUES {requested_values}) AS requested(symbol)
                        CROSS JOIN LATERAL (
                            SELECT symbol, price_close, {ohlc_cols}{", trade_volume" if has_volume else ""}
                            FROM {table}
                            WHERE {table}.symbol = requested.symbol
                              AND {table}.price_close > 0
                            ORDER BY {table}.date DESC, {table}.id DESC
                            LIMIT :history_limit
                        ) h
                    """), params)
                    rows = r.fetchall()

                    # Group by symbol (rows are DESC, so oldest last)
                    grouped: dict[str, list[Any]] = {}
                    for row in rows:
                        grouped.setdefault(row[0], []).append(row)

                    for sym, sym_rows in grouped.items():
                        sym_rows.reverse()  # oldest first
                        result[sym] = {
                            "closes": [r[1] for r in sym_rows if r[1]],
                            "highs": [r[3] or r[1] for r in sym_rows if r[1]],
                            "lows": [r[4] or r[1] for r in sym_rows if r[1]],
                            "volumes": [r[5] if has_volume and len(r) > 5 and r[5] else 0 for r in sym_rows],
                            "values": [r[1] or 0 for r in sym_rows],
                        }
        except Exception as e:
            logger.warning("Failed to fetch symbol histories: %s", e)

        return result

    # ── Voting ───────────────────────────────────────────────────────────────

    async def _apply_voting(
        self,
        signals: list[Any],
        ml_predictions: dict[str, dict[str, Any]],
        use_smart_money: bool = True,
    ) -> list[EnrichedSignal]:
        """Apply ML voting + Smart Money analysis to each signal."""
        from services.signal_voting_system import SignalVotingSystem

        connector = _get_ml_connector()
        voter = SignalVotingSystem(ml_connector=connector)

        # Pre-fetch Smart Money analysis for all symbols in parallel
        smart_money_analyses: dict[str, dict[str, Any]] = {}
        if use_smart_money:
            smart_money_analyses = await self._fetch_smart_money_analyses(signals)

        enriched: list[EnrichedSignal] = []

        for sig in signals:
            key = f"{sig.symbol}_{sig.market}"
            ml_pred = ml_predictions.get(key)
            smc_analysis = smart_money_analyses.get(key)

            try:
                vote = await voter.vote(
                    rule_signal=sig,
                    ml_prediction=ml_pred,
                    smart_money_analysis=smc_analysis,
                    strategy="weighted",
                )

                # SIG-05: only call ML boost when a real prediction exists; a
                # missing prediction contributes nothing (ml_score=0.0,
                # influence=0%) rather than a phantom 0.5 neutral score.
                if ml_pred is not None:
                    boost = connector.get_signal_boost(ml_pred, sig.score / 100.0)
                    ml_score_val = boost.get("ml_contribution", ml_pred.get("ml_score", 0.0))
                    ml_influence_val = boost.get("ml_influence_pct", 0.0)
                    boosted_score_val = boost.get("boosted_score", sig.score)
                else:
                    boost = {}
                    ml_score_val = 0.0
                    ml_influence_val = 0.0
                    boosted_score_val = sig.score

                enriched.append(EnrichedSignal(
                    symbol=sig.symbol,
                    name=sig.name,
                    market=sig.market,
                    direction=vote.final_direction,
                    timeframe=sig.timeframe,
                    entry_zone=sig.entry_zone,
                    stop_loss=sig.stop_loss,
                    targets=sig.targets,
                    risk_reward=sig.risk_reward,
                    position_sizing=sig.position_sizing,
                    confirmation_condition=sig.confirmation_condition,
                    reason=sig.reason,
                    invalidation=sig.invalidation,
                    trailing_stop=sig.trailing_stop,
                    price=sig.price,
                    change_pct=sig.change_pct,
                    rule_score=sig.score,
                    ml_score=ml_score_val,
                    boosted_score=boosted_score_val,
                    ml_influence_pct=ml_influence_val,
                    confidence=vote.final_confidence,
                    calibration_level="medium",  # will be calibrated in next stage
                    confidence_factors={},
                    vote_strategy=vote.strategy,
                    vote_direction_scores=vote.direction_votes,
                    source=f"voting_{vote.strategy}",
                    created_at=sig.created_at,
                    bar_confirmed=getattr(sig, "bar_confirmed", False),
                    bar_close_at=getattr(sig, "bar_close_at", None),
                    execution_status=getattr(sig, "execution_status", None),
                    session_profile=getattr(sig, "session_profile", "tse_equity"),
                ))
            except Exception as e:
                logger.warning("Voting failed for %s: %s — falling back to rule-based", sig.symbol, e)
                enriched.append(self._basic_enrich_single(sig))

        return enriched

    # ── Confidence Calibration ───────────────────────────────────────────────

    async def _apply_confidence_calibration(
        self, signals: list[EnrichedSignal],
    ) -> list[EnrichedSignal]:
        """Apply calibrated confidence scoring to each signal."""
        try:
            scorer = _get_confidence_scorer(session=self._session)
            calibrated: list[EnrichedSignal] = []

            for sig in signals:
                try:
                    result = await scorer.compute_confidence(
                        symbol=sig.symbol,
                        market=sig.market,
                        direction=sig.direction,
                        source=sig.source,
                        signal_strength=max(0.5, sig.confidence),  # floor at 0.5 for rule-based
                        ml_prediction={
                            "direction": sig.direction,
                            "confidence": sig.ml_score,
                            "direction_scores": sig.vote_direction_scores,
                        },
                        models_used=["rule_engine"] if sig.ml_score == 0 else ["ml_model"],
                    )
                    sig.confidence = result.confidence
                    sig.calibration_level = result.calibration_level
                    sig.confidence_factors = result.factors.to_dict()
                    sig.confidence_notes = result.notes
                except Exception as e:
                    logger.warning("Confidence calibration failed for %s: %s", sig.symbol, e)
                calibrated.append(sig)

            return calibrated
        except Exception as e:
            logger.warning("Confidence calibration batch failed: %s", e)
            return signals

    # ── Probability Calibration ───────────────────────────────────────────

    async def _apply_probability_calibration(
        self, signals: list[EnrichedSignal],
    ) -> list[EnrichedSignal]:
        """Apply probability calibration to each signal using historical accuracy data.

        Called AFTER voting (Stage 3) but BEFORE confidence calibration (Stage 4)
        so the calibrated probability can feed into the confidence scorer.
        """
        try:
            from services.probability_calibrator import ProbabilityCalibrator

            calibrator = ProbabilityCalibrator(session=self._session)
            calibrated: list[EnrichedSignal] = []

            for sig in signals:
                # Compute raw score before try block (available for fallback)
                raw = max(0.01, min(0.99, sig.ml_score if sig.ml_score > 0 else (sig.rule_score / 100.0)))

                try:
                    result = await calibrator.calibrate(
                        raw_score=raw,
                        market=sig.market,
                        timeframe=sig.timeframe,
                        direction=sig.direction,
                    )

                    sig.calibrated_probability = result.calibrated_probability
                    sig.calibration_version = result.calibration_version
                    sig.calibration_method = result.method

                    # Add notes about calibration to confidence notes
                    if result.notes:
                        sig.confidence_notes.extend(result.notes)

                except Exception as e:
                    logger.warning("Probability calibration failed for %s/%s: %s", sig.symbol, sig.market, e)
                    sig.calibrated_probability = raw
                    sig.calibration_method = "none"

                calibrated.append(sig)

            logger.info("Applied probability calibration to %d signals", len(calibrated))
            return calibrated

        except Exception as e:
            logger.warning("Probability calibration batch failed: %s", e)
            return signals

    # ── Signal Decision Engine ──────────────────────────────────────────────

    async def _apply_signal_decision(
        self, signals: list[EnrichedSignal],
        history_lengths: dict[str, int] | None = None,
        history_map: dict[str, dict[str, list[float]]] | None = None,
        market_open_by_market: dict[str, bool | None] | None = None,
        fund_sessions: Mapping[str, Any] | None = None,
    ) -> tuple[list[EnrichedSignal], list[EnrichedSignal]]:
        """Run the 10-gate decision engine on each signal.

        Returns (released_signals, rejected_signals).
        Watchlisted signals are kept in released_signals but tagged.
        """
        try:
            from services.signal_decision_engine import (
                SignalCandidate,
                SignalDecisionEngine,
            )

            # Policy is immutable config — cache it process-wide so the YAML
            # is parsed only once.  Session must stay per-call (DB scope).
            engine = SignalDecisionEngine(
                policy=_get_signal_policy(),
                session=self._session,
            )
            released: list[EnrichedSignal] = []
            rejected: list[EnrichedSignal] = []

            # Gate 9 context (audit D-03): read the portfolio risk state from
            # the paper-trading ledger ONCE per run. ``load_portfolio_risk``
            # returns an unapproved state when the ledger cannot be read, so
            # Gate 9 blocks instead of approving on missing data.
            from services.portfolio_risk import load_portfolio_risk

            risk_state = await load_portfolio_risk(self._session)
            if not risk_state.approved:
                logger.warning(
                    "Portfolio risk state unavailable (%s) — every candidate "
                    "will be blocked by Gate 9 (fail-closed)",
                    risk_state.reason,
                )

            for sig in signals:
                try:
                    # Parse string fields to numeric values
                    rr = self._parse_risk_reward(sig.risk_reward)
                    sl_pct = self._parse_stop_loss_pct(sig.stop_loss, sig.price)
                    target_pct = self._parse_target_pct(sig.targets, sig.price)

                    # Compute best/second class probabilities from vote scores
                    scores = sig.vote_direction_scores or {}
                    sorted_scores = sorted(scores.values(), reverse=True)
                    best_prob = sorted_scores[0] if len(sorted_scores) > 0 else sig.confidence
                    second_prob = sorted_scores[1] if len(sorted_scores) > 1 else 0.0

                    # Compute volatility_regime from change_pct (not hardcoded)
                    abs_change = abs(sig.change_pct) / 100.0
                    vol_regime = min(1.0, abs_change * 5)  # 0-20% change → 0-1.0 volatility

                    # Compute data quality score from available signal fields
                    available_fields = 0
                    total_expected = 4
                    if sig.price and sig.price > 0:
                        available_fields += 1
                    if sig.change_pct is not None:
                        available_fields += 1
                    if sig.confidence is not None:
                        available_fields += 1
                    if sig.rule_score is not None:
                        available_fields += 1
                    # Gate 1: total_price_points from real candle/history length
                    # when available (threaded from _fetch_symbol_histories via
                    # generate()); 0 when history is absent so compute_data_quality_score
                    # returns a low score and Gate 1 blocks the signal.  Using
                    # vote-coverage as a proxy (old: max(20, n_votes*10)) gave
                    # history_score=1.0 on 2 votes, hiding the missing data.
                    _real_len = (history_lengths or {}).get(sig.symbol, 0)
                    _price_points = int(_real_len) if _real_len and _real_len > 0 else 0
                    dqs = compute_data_quality_score(
                        total_fields=total_expected,
                        missing_fields=total_expected - available_fields,
                        total_price_points=_price_points,
                    )

                    # Compute liquidity score from real volume when available;
                    # fall back to an explicit degraded state (not a proxy calc)
                    # when no volume history exists for the symbol.
                    volumes = (history_map or {}).get(sig.symbol, {}).get("volumes", [])
                    real_volumes = [v for v in (volumes or []) if v and v > 0]
                    if len(real_volumes) >= 2:
                        avg_vol = sum(real_volumes[:-1]) / len(real_volumes[:-1])
                        last_vol = real_volumes[-1]
                        vol_ratio = last_vol / max(avg_vol, 1.0)
                        liq_score = min(1.0, 0.2 + vol_ratio * 0.5)
                        fill_prob = min(1.0, 0.25 + vol_ratio * 0.4)
                    else:
                        # No volume data — explicitly degraded, not a fake score
                        liq_score = 0.3
                        fill_prob = 0.4
                        logger.debug(
                            "No volume history for %s/%s — liquidity score degraded",
                            sig.symbol, sig.market,
                        )

                    # Gate 9 (audit D-03): the portfolio figures come from the
                    # paper-trading ledger via services.portfolio_risk — never
                    # fabricated. An unreadable ledger yields approved=False,
                    # which SignalDecisionEngine._gate_portfolio blocks.
                    portfolio_approved, open_risk, correlated_exp = risk_state.for_market(sig.market)

                    equity_market_open = (
                        market_open_by_market.get(sig.market)
                        if market_open_by_market is not None
                        and sig.market.lower() in {"stock", "tse", "tse_stock"}
                        else (
                            True
                            if market_open_by_market is None
                            and sig.market.lower() in {"stock", "tse", "tse_stock"}
                            else None
                        )
                    )
                    from services.signal_market_sessions import resolve_signal_market_open

                    candidate_market_open = resolve_signal_market_open(
                        session_profile=getattr(sig, "session_profile", "tse_equity"),
                        symbol=sig.symbol,
                        equity_market_open=equity_market_open,
                        fund_sessions=fund_sessions,
                    )

                    candidate = SignalCandidate(
                        signal_id=sig.symbol + "_" + sig.market + "_" + sig.timeframe,
                        symbol=sig.symbol,
                        name=sig.name,
                        market=sig.market,
                        direction=sig.direction,
                        timeframe=sig.timeframe,
                        raw_score=sig.rule_score / 100.0,
                        ml_score=sig.ml_score,
                        calibrated_probability=sig.calibrated_probability or sig.confidence,
                        boosted_score=sig.boosted_score,
                        active_models=1 if sig.ml_score > 0 else 0,
                        agreeing_models=1 if sig.ml_score > 0 else 0,
                        risk_reward=rr,
                        stop_loss_pct=sl_pct,
                        target_pct=target_pct,
                        price=sig.price,
                        signal_type="hybrid" if sig.ml_score > 0 else "rule",
                        best_class_probability=best_prob,
                        second_class_probability=second_prob,
                        source=sig.source,
                        # The session resolver distinguishes equities from
                        # funds/ETFs even when both were produced as ``stock``.
                        market_open=candidate_market_open,
                        bar_confirmed=getattr(sig, "bar_confirmed", False),
                        bar_close_at=getattr(sig, "bar_close_at", None),
                        execution_status=getattr(sig, "execution_status", None),
                        data_quality_score=dqs,
                        volatility_regime=vol_regime,
                        liquidity_score=liq_score,
                        fill_probability=fill_prob,
                        feature_drift=0.0,
                        portfolio_risk_approved=portfolio_approved,
                        open_risk_pct=open_risk,
                        correlated_exposure_pct=correlated_exp,
                    )

                    decision = await engine.evaluate(candidate)
                    grade = engine.signal_grade(decision)

                    # Store decision results on the signal
                    sig.calibrated_probability = decision.calibrated_probability
                    sig.effective_threshold = decision.effective_threshold
                    sig.net_expectancy_r = decision.net_expectancy_r
                    sig.gate_results = [g.to_dict() for g in decision.gate_results]
                    sig.decision_verdict = decision.verdict.value
                    sig.decision_grade = grade

                    # Split by verdict
                    if decision.verdict.value == "reject":
                        rejected.append(sig)
                    else:
                        released.append(sig)

                except Exception as inner_e:
                    logger.warning("Decision engine failed for %s: %s — rejecting signal", sig.symbol, inner_e)
                    sig.decision_verdict = "reject"
                    sig.decision_grade = "REJECTED_ON_ERROR"
                    rejected.append(sig)

            logger.info(
                "Signal decisions: %d released, %d watchlisted, %d rejected",
                len(released),
                sum(1 for s in released if s.decision_verdict == "watchlist"),
                len(rejected),
            )
            return released, rejected

        except Exception as e:
            logger.warning("Signal decision batch failed: %s — rejecting all signals", e)
            for sig in signals:
                sig.decision_verdict = "reject"
                sig.decision_grade = "REJECTED_ON_ERROR"
            return [], signals

    # ── Basic Enrich (no ML) ────────────────────────────────────────────────

    def _basic_enrich(self, signals: list[Any]) -> list[EnrichedSignal]:
        """Enrich signals without ML/voting — just wrap in EnrichedSignal."""
        return [self._basic_enrich_single(s) for s in signals]

    def _basic_enrich_single(self, sig: Any) -> EnrichedSignal:
        return EnrichedSignal(
            symbol=sig.symbol,
            name=sig.name,
            market=sig.market,
            direction=sig.direction,
            timeframe=sig.timeframe,
            entry_zone=sig.entry_zone,
            stop_loss=sig.stop_loss,
            targets=sig.targets,
            risk_reward=sig.risk_reward,
            position_sizing=sig.position_sizing,
            confirmation_condition=sig.confirmation_condition,
            reason=sig.reason,
            invalidation=sig.invalidation,
            trailing_stop=sig.trailing_stop,
            price=sig.price,
            change_pct=sig.change_pct,
            rule_score=sig.score,
            ml_score=0.0,
            boosted_score=sig.score,
            ml_influence_pct=0.0,
            confidence=sig.confidence,
            calibration_level="high" if sig.confidence > 0.6 else "medium" if sig.confidence > 0.4 else "low",
            confidence_factors={},
            vote_strategy="rule_only",
            vote_direction_scores={sig.direction: 1.0},
            source=sig.source,
            created_at=sig.created_at,
            bar_confirmed=getattr(sig, "bar_confirmed", False),
            bar_close_at=getattr(sig, "bar_close_at", None),
            execution_status=getattr(sig, "execution_status", None),
            session_profile=getattr(sig, "session_profile", "tse_equity"),
        )

    # ── Smart Money Analysis ──────────────────────────────────────────────

    async def _fetch_smart_money_analyses(
        self, signals: list[Any],
    ) -> dict[str, dict[str, Any]]:
        """Fetch Smart Money analysis for each unique symbol in parallel.

        Returns dict keyed by "{symbol}_{market}" with SmartMoneyService output.
        """
        result: dict[str, dict[str, Any]] = {}
        try:
            from services.smart_money_service import SmartMoneyService

            # SmartMoneyService reads stock-specific BrsApi tables
            # (``brsapi_symbol_snapshots`` and daily stock history). Running it
            # for gold/crypto/IME/commodity symbols only creates failed DB
            # lookups and can dominate the two-minute signal cycle. Keep the
            # scope explicit and key by market as well as symbol so identical
            # labels from different markets cannot overwrite one another.
            unique_keys: dict[str, str] = {}  # ``symbol_market`` -> symbol
            for sig in signals:
                if str(sig.market).lower() not in {"stock", "tse", "tse_stock"}:
                    continue
                key = f"{sig.symbol}_{sig.market}"
                unique_keys.setdefault(key, sig.symbol)

            if not unique_keys:
                return result

            # SmartMoneyService needs a session + brsapi to fetch real data
            from core.database import async_session_factory

            if async_session_factory is None:
                logger.warning("No DB session available for Smart Money analysis")
                return result

            # One session and three bounded batch reads avoid opening a session
            # and issuing three queries for every symbol in the signal cycle.
            async with async_session_factory() as session:
                smc_service = SmartMoneyService(session=session)
                analyze_results = await smc_service.analyze_many(list(unique_keys.values()))

            for key, sym in unique_keys.items():
                res = analyze_results.get(sym)
                if res is None or not res.success or not res.value:
                    continue
                smc_data = res.value
                # Skip if data was rejected (quality too low)
                if smc_data.get("meta", {}).get("analysis_mode") == "rejected":
                    continue
                if smc_data.get("smart_money_score", 0.0) > 0.0:
                    result[key] = smc_data

            logger.info("Fetched Smart Money analysis for %d/%d symbols", len(result), len(unique_keys))
        except Exception as e:
            logger.warning("Smart Money analysis batch failed: %s", e)

        return result

    # ── Parsing Helpers ─────────────────────────────────────────────────────

    @staticmethod
    def _parse_risk_reward(rr_str: str) -> float:
        """Parse risk/reward string like '2.5', '1:2.5', '۱ به ۱.۳' to float."""
        if not rr_str:
            return 0.0
        _PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")  # noqa: N806
        normalized = rr_str.translate(_PERSIAN_DIGITS)
        # Try direct parse
        try:
            return float(normalized)
        except ValueError:
            pass
        # Try format like '1:2.5' or '1 به 2.5' or '1:3'
        if ":" in normalized or " به " in normalized:
            sep = ":" if ":" in normalized else " به "
            parts = normalized.split(sep)
            if len(parts) == 2:
                try:
                    return float(parts[1].strip())
                except ValueError:
                    pass
        # Try extracting numbers with regex
        nums = re.findall(r"[\d.]+(?:e[\d]+)?", normalized.replace(",", "."))
        for n in nums:
            try:
                val = float(n)
                if 0.1 <= val <= 100:
                    return val
            except ValueError:
                continue
        return 0.0

    @staticmethod
    def _normalize_digits(s: str) -> str:
        """Normalize Persian/Arabic digits to ASCII."""
        return s.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789"))

    @staticmethod
    def _parse_stop_loss_pct(sl_str: str, price: float) -> float:
        """Parse stop loss string to percentage. Returns 0.0 when unresolvable.

        SIG-11: Callers must treat 0.0 as "unknown/missing" and apply their
        own explicit fallback rather than receiving a fabricated 5% default.
        """
        if not sl_str or price <= 0:
            return 0.0
        normalized = QuantSignalOrchestrator._normalize_digits(sl_str)
        cleaned = re.sub(r",(\d{3})(?!\d)", r"\1", normalized)
        cleaned = cleaned.replace(",", ".")
        nums = re.findall(r"[\d.]+(?:e[\d]+)?", cleaned)
        if nums:
            try:
                val = float(nums[0])
                if "%" in normalized:
                    return abs(val) / 100.0
                # Assume IRR amount: compute as % of price
                pct = abs(val - price) / max(price, 0.001)
                if 0.001 <= pct <= 0.5:  # 0.1% to 50%
                    return pct
            except (ValueError, IndexError):
                pass
        return 0.0

    @staticmethod
    def _parse_target_pct(target_str: str, price: float) -> float:
        """Parse first target from targets string to percentage gain."""
        if not target_str or price <= 0:
            return 0.0
        normalized = QuantSignalOrchestrator._normalize_digits(target_str)
        cleaned = re.sub(r",(\d{3})(?!\d)", r"\1", normalized)
        # Replace remaining comma with dot (decimal separator)
        cleaned = cleaned.replace(",", ".")
        # Extract numbers
        nums = re.findall(r"[\d.]+(?:e[\d]+)?", cleaned)
        if nums:
            try:
                val = float(nums[0])
                if "%" in normalized:
                    return abs(val) / 100.0
                pct = abs(val - price) / max(price, 0.001)
                if 0.001 <= pct <= 5:
                    return pct
            except (ValueError, IndexError):
                pass
        return 0.0

    # ── DB Table Checks ──────────────────────────────────────────────────

    @staticmethod
    async def _ensure_db_tables() -> None:
        """Compatibility hook for callers that used to trigger runtime DDL.

        Alembic owns the signal tables.  Keeping this hook as a no-op avoids a
        schema mutation from an API/scheduler request; missing or unavailable
        tables are handled by the existing accuracy breaker and persistence
        error boundaries, which fail closed instead of creating partial schema.
        """
        return None

    # ── Feedback Loop: Outcome Recording + Auto-Retrain ───────────────────

    # In-memory tracker for scheduled retrains (avoids querying non-existent table)
    _last_scheduled_retrain: float | None = None
    # Initialize the outcome-recording throttle to NOW so a freshly-started
    # process does not run the heavy evaluation/retrain feedback loop on its
    # very first API request (the loop only runs again 6h later).
    _last_outcome_record: float = 0.0
    _outcome_throttle_started: bool = False

    async def _record_outcomes_and_retrain(
        self, accuracy_snapshot: dict[str, float],
    ) -> tuple[list[dict[str, Any]], dict[str, float]]:
        """Evaluate past signals, record outcomes, and auto-retrain if accuracy drops.

        This closes the feedback loop:
          persist → wait for prediction period → evaluate → record → check accuracy → retrain

        Returns list of retrain reports (empty if no retrain was needed).
        """
        retrain_reports: list[dict[str, Any]] = []

        try:
            # 0. Throttle the whole feedback loop — evaluating + retraining is
            #    heavy and would otherwise run on every single request. Run at
            #    most once per 6 hours (this is fine: signals need >= 5 days
            #    before their outcome can even be evaluated). The very first
            #    call of a freshly-started process also skips the loop so the
            #    first API request is never blocked by evaluation + retraining.
            now = time.time()
            if not QuantSignalOrchestrator._outcome_throttle_started:
                QuantSignalOrchestrator._outcome_throttle_started = True
                QuantSignalOrchestrator._last_outcome_record = now
                return retrain_reports, accuracy_snapshot
            if (now - QuantSignalOrchestrator._last_outcome_record) < 6 * 3600:
                return retrain_reports, accuracy_snapshot
            QuantSignalOrchestrator._last_outcome_record = now

            # 1. Evaluate and record outcomes for past signals
            outcomes_recorded = await self._evaluate_past_signals()
            logger.info("Recorded %d past signal outcomes", outcomes_recorded)

            # 2. Refresh accuracy after recording new outcomes
            accuracy_snapshot = await self._get_accuracy_snapshot()

            # 3. Check each market's accuracy against threshold
            ACCURACY_THRESHOLD = 55.0  # percent  # noqa: N806
            low_accuracy_markets: list[str] = []

            for market, acc in accuracy_snapshot.items():
                if market == "overall":
                    continue
                if acc < ACCURACY_THRESHOLD:
                    low_accuracy_markets.append(market)
                    logger.warning(
                        "Market '%s' accuracy %.1f%% below threshold %.1f%% — triggering retrain",
                        market, acc, ACCURACY_THRESHOLD,
                    )

            if not low_accuracy_markets and not self._should_scheduled_retrain():
                return retrain_reports, accuracy_snapshot

            # 4. Trigger auto-retrain for low-accuracy markets
            if low_accuracy_markets:
                from services.auto_retrain_pipeline import AutoRetrainPipeline

                pipeline = AutoRetrainPipeline()
                for market in low_accuracy_markets:
                    try:
                        result = await pipeline.check_and_retrain(
                            market=market,
                            force=True,  # force retrain when accuracy drops
                            trigger="accuracy_drop",
                        )
                        if result.success and result.value:
                            retrain_reports.append(result.value.to_dict())
                    except Exception as e:
                        logger.error("Auto-retrain failed for %s: %s", market, e)

            # 5. Also do a periodic retrain every 7 days for all markets
            if self._should_scheduled_retrain():
                from services.auto_retrain_pipeline import AutoRetrainPipeline

                pipeline = AutoRetrainPipeline()
                all_markets = [m for m in accuracy_snapshot if m != "overall"] or [
                    "stock", "gold", "currency", "crypto", "option", "commodity", "ime"
                ]
                existing = {r.get("market") for r in retrain_reports}
                for market in all_markets:
                    if market in existing:
                        continue
                    try:
                        result = await pipeline.check_and_retrain(
                            market=market, force=True, trigger="scheduled",
                        )
                        if result.success and result.value:
                            retrain_reports.append(result.value.to_dict())
                    except Exception as e:
                        logger.error("Scheduled retrain failed for %s: %s", market, e)

                # Update timestamp
                QuantSignalOrchestrator._last_scheduled_retrain = time.time()

        except Exception as e:
            logger.warning("Outcome recording / retrain check failed: %s", e)

        return retrain_reports, accuracy_snapshot

    def _should_scheduled_retrain(self) -> bool:
        """Check if >= 7 days since last scheduled retrain (in-memory tracking).

        Returns False when never retrained: on a fresh process we don't want
        the first API request to trigger a multi-minute retrain of every
        market. The periodic retrain is also available as the explicit
        ``/multi-market-signals/retrain`` endpoint and scheduler job.
        """
        if QuantSignalOrchestrator._last_scheduled_retrain is None:
            return False  # never retrained — don't block first request
        seconds_since = time.time() - QuantSignalOrchestrator._last_scheduled_retrain
        return seconds_since >= 7 * 24 * 3600

    @staticmethod
    def _parse_signal_generated_at(value: Any) -> datetime | None:
        """Normalize the producer timestamp used by the accuracy ledger.

        A missing or malformed timestamp is not replaced with persistence time;
        such a signal is ineligible for point-in-time accuracy evidence.
        """
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return None
        else:
            return None
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(UTC).replace(tzinfo=None)
        return parsed

    async def _persist_pending_signals(self, signals: list[EnrichedSignal]) -> int:
        """Persist signals to signal_accuracy table as pending (no outcome yet).

        This enables the feedback loop: next time generate() runs,
        _evaluate_past_signals() will find these rows with NULL outcome_set_at
        and evaluate them against current prices.
        """
        inserted = 0
        try:
            from core.database import async_session_factory
            from core.ids import new_id
            if async_session_factory is None:
                return 0

            async with async_session_factory() as session:
                # Dedupe guard: the pipeline runs repeatedly (every cache TTL /
                # background rebuild), so the same signal would otherwise be
                # inserted thousands of times under new ids — flooding the
                # table and skewing accuracy stats with copies of one signal.
                # Only one PENDING (unevaluated) row is kept per
                # (symbol, market, direction, timeframe); once it is evaluated
                # (outcome_set_at IS NOT NULL) a fresh signal can be inserted.
                # SIG-07: cap staleness at 30 days — rows older than that
                # will never be evaluated and permanently block new inserts
                # for the same (symbol, market, direction, timeframe) key.
                r = await session.execute(text("""
                    SELECT DISTINCT symbol, market, direction, timeframe
                    FROM signal_accuracy
                    WHERE outcome_set_at IS NULL
                      AND generated_at > NOW() - INTERVAL '30 days'
                """))
                pending_keys = {
                    (row[0], row[1], row[2], row[3]) for row in r.fetchall()
                }

                for sig in signals:
                    try:
                        from services.signal_lifecycle import is_definitive_signal

                        # A generated row may be useful to the dashboard as a
                        # pending observation, but it cannot enter the
                        # historical accuracy ledger until the producer has
                        # explicitly confirmed the source bar is closed.
                        if not is_definitive_signal(
                            sig.direction, sig.bar_confirmed, sig.bar_close_at
                        ):
                            logger.debug(
                                "Skipping unconfirmed signal %s/%s from definitive ledger",
                                sig.symbol,
                                sig.direction,
                            )
                            continue

                        # Skip hold/wait — they have no tradable outcome and
                        # only pollute the accuracy table (e.g. IME 100% acc
                        # from 875 holds).
                        if sig.direction in ("hold", "wait"):
                            continue
                        key = (sig.symbol, sig.market, sig.direction, sig.timeframe)
                        if key in pending_keys:
                            continue
                        generated_at = self._parse_signal_generated_at(sig.created_at)
                        if generated_at is None:
                            logger.debug(
                                "Skipping signal %s/%s without a valid producer timestamp",
                                sig.symbol,
                                sig.direction,
                            )
                            continue
                        pending_keys.add(key)

                        record_id = new_id("sacc")
                        sig_id = new_id("sig")

                        # F3: insert into `signals` first so signal_accuracy.signal_id
                        # has a real parent row (100% orphan rate before this fix).
                        await session.execute(text("""
                            INSERT INTO signals (
                                id, symbol, signal_type, direction, source,
                                timeframe, market, entry, confidence, strength,
                                generated_at, status, schema_version
                            ) VALUES (
                                :id, :symbol, :signal_type, :direction, :source,
                                :timeframe, :market, :entry, :confidence, :strength,
                                :generated_at, 'pending', 1
                            )
                            ON CONFLICT (id) DO NOTHING
                        """), {
                            "id": sig_id,
                            "symbol": sig.symbol,
                            "signal_type": sig.direction,
                            "direction": sig.direction,
                            "source": sig.source or "quant",
                            "timeframe": sig.timeframe,
                            "market": sig.market,
                            "entry": sig.price,
                            "confidence": sig.confidence,
                            "strength": sig.boosted_score / 100.0,
                            "generated_at": generated_at,
                        })

                        # SIG-01: compute numeric target/stop prices from signal
                        # string fields at INSERT time so the evaluator can read them
                        # back instead of using hardcoded 5%/10%/3% percentages.
                        _sl_pct = QuantSignalOrchestrator._parse_stop_loss_pct(sig.stop_loss, sig.price)
                        _t_pct = QuantSignalOrchestrator._parse_target_pct(sig.targets, sig.price)
                        if sig.direction == "buy":
                            _t1 = sig.price * (1 + _t_pct) if _t_pct else sig.price * 1.05
                            _t2 = sig.price * (1 + _t_pct * 2) if _t_pct else sig.price * 1.10
                            _sl = sig.price * (1 - _sl_pct) if _sl_pct else sig.price * 0.97
                        else:
                            _t1 = sig.price * (1 - _t_pct) if _t_pct else sig.price * 0.95
                            _t2 = sig.price * (1 - _t_pct * 2) if _t_pct else sig.price * 0.90
                            _sl = sig.price * (1 + _sl_pct) if _sl_pct else sig.price * 1.03

                        stmt = text("""
                            INSERT INTO signal_accuracy (
                                id, signal_id, symbol, market, source,
                                direction, timeframe,
                                signal_price, signal_strength, signal_confidence,
                                ml_score, rule_score,
                                target1_price, target2_price, stop_loss_price,
                                generated_at
                            ) VALUES (
                                :id, :signal_id, :symbol, :market, :source,
                                :direction, :timeframe,
                                :signal_price, :signal_strength, :signal_confidence,
                                :ml_score, :rule_score,
                                :target1_price, :target2_price, :stop_loss_price,
                                :generated_at
                            )
                        """)
                        # SIG-15: use a savepoint so a single INSERT failure does
                        # not abort the entire outer transaction.  PostgreSQL
                        # aborts the connection on any error; without a savepoint
                        # the `continue` on the except branch leaves the session in
                        # an error state and all subsequent inserts fail silently.
                        async with session.begin_nested():
                            await session.execute(stmt, {
                                "id": record_id,
                                "signal_id": sig_id,
                                "symbol": sig.symbol,
                                "market": sig.market,
                                "source": sig.source,
                                "direction": sig.direction,
                                "timeframe": sig.timeframe,
                                "signal_price": sig.price,
                                "signal_strength": sig.confidence * (sig.boosted_score / 100.0),
                                "signal_confidence": sig.confidence,
                                "ml_score": sig.ml_score,
                                "rule_score": sig.rule_score,
                                "target1_price": _t1,
                                "target2_price": _t2,
                                "stop_loss_price": _sl,
                                "generated_at": generated_at,
                            })
                        inserted += 1
                    except Exception as ins_err:
                        logger.debug("Failed to persist signal %s: %s", sig.symbol, ins_err)
                        continue

                if inserted > 0:
                    await session.commit()
                    # F6: also record into signal_performance for the feedback
                    # weight-accuracy loop (SignalPerformanceTracker private table)
                    try:
                        from services.signal_performance_tracker import SignalPerformanceTracker
                        tracker = SignalPerformanceTracker(session=session)
                        await tracker.ensure_tables()
                        for sig in signals:
                            if sig.direction not in ("hold", "wait"):
                                await tracker.record_signal(
                                    signal_id=new_id("spf"),
                                    symbol=sig.symbol,
                                    direction=sig.direction,
                                    entry_price=sig.price,
                                    source=sig.source or "quant",
                                )
                        await session.commit()
                    except Exception as sp_err:
                        logger.debug("signal_performance record failed: %s", sp_err)
                if inserted < len(signals):
                    logger.info("Persisted %d new pending signals (%d already pending / hold skipped)", inserted, len(signals) - inserted)
                else:
                    logger.info("Persisted %d signals as pending for future evaluation", inserted)

        except Exception as e:
            logger.warning("Failed to persist pending signals: %s", e)

        return inserted

    @staticmethod
    def _horizon_days(timeframe: str) -> int:
        """Calendar days to wait before evaluating a signal for a given timeframe."""
        return {
            "daily": 2, "1d": 2,
            "2day": 3, "3day": 5,
            "weekly": 8, "1w": 8,
            "monthly": 23, "1m": 23,
            "quarterly": 65, "3m": 65,
        }.get(timeframe, 5)

    async def _evaluate_past_signals(self) -> int:
        """Evaluate signals whose prediction window has ended.

        Uses SignalAccuracyTracker.evaluate_signal() to avoid code duplication.
        Updates each pending signal_accuracy row with the outcome.
        """
        recorded = 0
        try:
            from core.database import async_session_factory
            from services.signal_accuracy_tracker import SignalAccuracyTracker

            if async_session_factory is None:
                return 0

            tracker = SignalAccuracyTracker()

            async with async_session_factory() as session:
                now = datetime.now(UTC).replace(tzinfo=None)  # DB column is TIMESTAMP WITHOUT TZ
                # Sweep 90 days back to cover quarterly signals; each row is then
                # filtered per-timeframe so we only grade once the prediction
                # window for THAT timeframe has fully elapsed.
                cutoff_start = now - timedelta(days=90)

                # Horizon-aware cutoff: a daily signal needs 2 days, weekly 8,
                # monthly 23, quarterly 65. Unknown timeframes get 5 days.
                r = await session.execute(text("""
                    SELECT sa.id, sa.signal_id, sa.symbol, sa.market,
                           sa.source, sa.direction, sa.timeframe,
                           sa.signal_price, sa.signal_strength, sa.signal_confidence,
                           sa.ml_score, sa.rule_score, sa.generated_at,
                           sa.target1_price, sa.target2_price, sa.stop_loss_price
                    FROM signal_accuracy sa
                    WHERE sa.outcome_set_at IS NULL
                      AND sa.source NOT IN (
                          'options-product-v1',
                          'gold-product-v1',
                          'silver-product-v1'
                      )
                      AND sa.generated_at >= :cutoff_start
                      AND sa.generated_at <= (
                          :now - (
                              CASE sa.timeframe
                                  WHEN 'daily'     THEN INTERVAL '2 days'
                                  WHEN '1d'        THEN INTERVAL '2 days'
                                  WHEN '2day'      THEN INTERVAL '3 days'
                                  WHEN '3day'      THEN INTERVAL '5 days'
                                  WHEN 'weekly'    THEN INTERVAL '8 days'
                                  WHEN '1w'        THEN INTERVAL '8 days'
                                  WHEN 'monthly'   THEN INTERVAL '23 days'
                                  WHEN '1m'        THEN INTERVAL '23 days'
                                  WHEN 'quarterly' THEN INTERVAL '65 days'
                                  WHEN '3m'        THEN INTERVAL '65 days'
                                  ELSE INTERVAL '5 days'
                              END
                          )
                      )
                    ORDER BY sa.generated_at ASC
                    LIMIT 100
                """), {"cutoff_start": cutoff_start, "now": now})
                pending_rows = r.fetchall()

                if not pending_rows:
                    return 0

                for row in pending_rows:
                    try:
                        signal_id = row[1]
                        symbol = row[2]
                        market = row[3]
                        direction = row[5]
                        timeframe = row[6] or "daily"
                        signal_price = float(row[7] or 0)
                        generated_at = row[12]

                        if signal_price <= 0:
                            continue

                        # Compute due_date: the Gregorian date at which the signal
                        # horizon has elapsed (generated_at + horizon_days).
                        from datetime import timedelta as _td
                        if isinstance(generated_at, datetime):
                            due_date = (generated_at + _td(days=self._horizon_days(timeframe))).date()
                        else:
                            due_date = None

                        # For stock/option signals fetch the closing price from
                        # brsapi_historical_daily at or just after due_date.
                        # For other markets we fall back to current snapshot price
                        # (historical tables lack a reliable Gregorian date index).
                        exit_price: float | None = None
                        high_price: float | None = None
                        low_price: float | None = None
                        if market in ("stock", "option") and due_date is not None:
                            # Range high/low over the full holding period for accurate
                            # stop-out and target hit detection.
                            start_date = generated_at.date() if isinstance(generated_at, datetime) else due_date
                            # F10: gregorian_date stores fetch timestamp (19 distinct values),
                            # not trade date.  Use jalali_to_gregorian(date) which converts
                            # the Jalali string column to a real Gregorian DATE (function
                            # installed by migration 0109).  Also fix column names:
                            # price_max/price_min, not price_high/price_low.
                            r2 = await session.execute(text("""
                                SELECT
                                    MAX(price_max),
                                    MIN(price_min),
                                    (SELECT price_close
                                     FROM brsapi_historical_daily h2
                                     WHERE h2.symbol = :symbol
                                       AND jalali_to_gregorian(h2.date) >= :due_date
                                     ORDER BY jalali_to_gregorian(h2.date) ASC
                                     LIMIT 1) AS exit_close
                                FROM brsapi_historical_daily
                                WHERE symbol = :symbol
                                  AND jalali_to_gregorian(date) BETWEEN :start_date AND :due_date
                            """), {"symbol": symbol, "due_date": due_date, "start_date": start_date})
                            pr = r2.fetchone()
                            if pr and pr[2] and float(pr[2]) > 0:
                                exit_price = float(pr[2])
                                high_price = float(pr[0]) if pr[0] else None
                                low_price = float(pr[1]) if pr[1] else None

                        if exit_price is None:
                            # Fallback: use latest snapshot (non-stock markets or
                            # no historical row found near the horizon date).
                            snap_table_map = {
                                "stock": ("brsapi_symbol_snapshots", "price_last", "symbol"),
                                "gold": ("brsapi_gold_coin_prices", "price", "symbol"),
                                "currency": ("brsapi_currency_prices", "price", "symbol"),
                                "crypto": ("brsapi_crypto_prices", "price_usd", "symbol"),
                                "option": ("brsapi_symbol_snapshots", "price_last", "symbol"),
                                "commodity": ("brsapi_commodity_prices", "price", "symbol"),
                                "ime": ("brsapi_ime_futures", "price_last", "contract_code"),
                            }
                            table, price_col, lookup_col = snap_table_map.get(
                                market, ("brsapi_symbol_snapshots", "price_last", "symbol")
                            )
                            r2 = await session.execute(text(f"""
                                SELECT {price_col}
                                FROM {table}
                                WHERE {lookup_col} = :symbol
                                ORDER BY id DESC
                                LIMIT 1
                            """), {"symbol": symbol})
                            price_row = r2.fetchone()
                            if not price_row or not price_row[0] or float(price_row[0]) <= 0:
                                continue
                            exit_price = float(price_row[0])

                        entry_price = signal_price

                        # Use SignalAccuracyTracker for evaluation
                        signal_dict = {
                            "id": signal_id,
                            "symbol": symbol,
                            "market": market,
                            "source": row[4] or "rule_based",
                            "direction": direction,
                            "timeframe": row[6] or "daily",
                            "price": signal_price,
                            "strength": float(row[8] or 0),
                            "confidence": float(row[9] or 0),
                            "ml_score": safe_row_float(row, idx=10),
                            "rule_score": safe_row_float(row, idx=11),
                        }
                        # SIG-01: use stored target/stop prices persisted at signal
                        # INSERT time (migration 0128).  Fall back to hardcoded pcts
                        # only for rows inserted before this fix (NULL columns).
                        _stored_t1 = row[13]
                        _stored_t2 = row[14]
                        _stored_sl = row[15]
                        if _stored_t1 and float(_stored_t1) > 0:
                            target1_est = float(_stored_t1)
                            target2_est = float(_stored_t2) if _stored_t2 and float(_stored_t2) > 0 else target1_est
                            stop_est = float(_stored_sl) if _stored_sl and float(_stored_sl) > 0 else (signal_price * 0.97 if direction == "buy" else signal_price * 1.03)
                        else:
                            target1_est = signal_price * 1.05 if direction == "buy" else signal_price * 0.95
                            target2_est = signal_price * 1.10 if direction == "buy" else signal_price * 0.90
                            stop_est = signal_price * 0.97 if direction == "buy" else signal_price * 1.03

                        outcome = await tracker.evaluate_signal(
                            signal=signal_dict,
                            entry_price=entry_price,
                            exit_price=exit_price,
                            high_price=high_price,
                            low_price=low_price,
                            target1=target1_est,
                            target2=target2_est,
                            stop_loss=stop_est,
                        )

                        # Update the row with outcome data (F4: include hit_target/stopped_out)
                        stmt = text("""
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
                        """)
                        await session.execute(stmt, {
                            "id": row[0],
                            "actual_return_pct": outcome.actual_return_pct,
                            "direction_correct": outcome.direction_correct,
                            "max_profit_pct": outcome.max_profit_pct,
                            "max_loss_pct": outcome.max_loss_pct,
                            "hit_target1": outcome.hit_target1,
                            "hit_target2": outcome.hit_target2,
                            "stopped_out": outcome.stopped_out,
                            "entry_price": entry_price,
                            "exit_price": exit_price,
                            "outcome_set_at": datetime.now(UTC).replace(tzinfo=None),
                        })
                        recorded += 1

                    except Exception as eval_err:
                        logger.debug("Failed to evaluate signal %s: %s", row[1] if row else "?", eval_err)
                        continue

                if recorded > 0:
                    await session.commit()
                    logger.info("Evaluated and recorded %d past signal outcomes", recorded)

        except Exception as e:
            logger.warning("Past signal evaluation failed: %s", e)

        return recorded

    async def _get_accuracy_snapshot(self) -> dict[str, float]:
        """Get current accuracy snapshot for all markets."""
        try:
            from services.signal_accuracy_tracker import SignalAccuracyTracker

            tracker = SignalAccuracyTracker(session=self._session)
            result = await tracker.get_accuracy_by_market(days=90)

            if result.success and result.value:
                items = result.value.items if hasattr(result.value, "items") else []
                # get_accuracy_by_market groups by (market, source) so multiple
                # rows can exist per market.  Aggregate correct/total across all
                # sources so we get one accuracy figure per market, not last-wins.
                market_totals: dict[str, dict[str, int]] = {}
                for item in items:
                    market = item.get("market", "?")
                    if market not in market_totals:
                        market_totals[market] = {"correct": 0, "total": 0}
                    market_totals[market]["correct"] += int(item.get("correct", 0))
                    market_totals[market]["total"] += int(item.get("total", 0))
                # Only include markets with enough samples to make a statistically
                # meaningful accuracy judgment; sparse markets would fire false
                # retrain alerts (e.g. 0% from a single wrong signal).
                _MIN_SNAPSHOT_SAMPLES = 20  # noqa: N806
                snapshot: dict[str, float] = {
                    market: round((v["correct"] / max(v["total"], 1)) * 100, 2)
                    for market, v in market_totals.items()
                    if v["total"] >= _MIN_SNAPSHOT_SAMPLES
                }
                # Overall average
                if snapshot:
                    snapshot["overall"] = round(sum(snapshot.values()) / len(snapshot), 2)
                return snapshot
        except Exception as e:
            logger.warning("Accuracy snapshot unavailable: %s", e)

        return {}


# ── Singletons ────────────────────────────────────────────────────────────────
# MLSignalConnector and ConfidenceScorer are stateless workers; re-instantiating
# them on every call wastes initialisation overhead and prevents any internal
# caching they may hold.  One module-level instance per process is enough.

_orchestrator: QuantSignalOrchestrator | None = None
_ml_connector: Any = None
_confidence_scorer: Any = None
_signal_policy: Any = None  # SignalPolicy — parsed once, never mutated


def get_orchestrator() -> QuantSignalOrchestrator:
    global _orchestrator
    if _orchestrator is None:
        _orchestrator = QuantSignalOrchestrator()
    return _orchestrator


def _get_ml_connector() -> Any:
    global _ml_connector
    if _ml_connector is None:
        from services.ml_signal_connector import MLSignalConnector
        _ml_connector = MLSignalConnector()
    return _ml_connector


def _get_confidence_scorer(session: Any = None) -> Any:
    global _confidence_scorer
    if _confidence_scorer is None:
        from services.confidence_scorer import ConfidenceScorer
        _confidence_scorer = ConfidenceScorer(session=session)
    return _confidence_scorer


_SIGNAL_POLICY_PATH = str(_REPO_ROOT / "config" / "signal_policy.yaml")


def _get_signal_policy(policy_path: str = _SIGNAL_POLICY_PATH) -> Any:
    """Return the cached SignalPolicy, parsing the YAML only on the first call."""
    global _signal_policy
    if _signal_policy is None:
        from services.signal_decision_engine import SignalPolicy
        _signal_policy = SignalPolicy(json_path=policy_path)
    return _signal_policy
