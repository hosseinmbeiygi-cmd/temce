"""Deterministic, fail-closed opportunity ranking with explicit data provenance.

This module deliberately has no database/provider dependencies. Callers supply a
point-in-time snapshot; missing, stale, malformed or identity-conflicted inputs
are quarantined rather than imputed.
"""

from __future__ import annotations

import math
from collections import Counter
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Market(StrEnum):
    EQUITY = "EQUITY"
    GOLD_FUND = "GOLD_FUND"
    FIXED_INCOME = "FIXED_INCOME"


class InstrumentStatus(StrEnum):
    ACTIVE = "ACTIVE"
    HALTED = "HALTED"
    PROHIBITED = "PROHIBITED"
    UNKNOWN = "UNKNOWN"


class ConfidenceLevel(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class QuarantineReason(StrEnum):
    STALE_QUOTE = "STALE_QUOTE"
    STALE_MARKET_DATA = "STALE_MARKET_DATA"
    IDENTITY_MISMATCH = "IDENTITY_MISMATCH"
    MISSING_IDENTITY = "MISSING_IDENTITY"
    HALTED = "HALTED"
    PROHIBITED = "PROHIBITED"
    UNKNOWN_STATUS = "UNKNOWN_STATUS"
    MISSING_DEPTH = "MISSING_DEPTH"
    NO_MARKET_DEPTH = "NO_MARKET_DEPTH"
    MISSING_REAL_FLOW = "MISSING_REAL_FLOW"
    DUPLICATE_IDENTITY = "DUPLICATE_IDENTITY"
    INVALID_NUMERIC_DATA = "INVALID_NUMERIC_DATA"
    INVALID_TIMESTAMP = "INVALID_TIMESTAMP"
    MISSING_QUOTE = "MISSING_QUOTE"
    MISSING_MARKET_DATA = "MISSING_MARKET_DATA"
    MISSING_NAV = "MISSING_NAV"
    MISSING_UNDERLYING_DATA = "MISSING_UNDERLYING_DATA"
    MISSING_TOTAL_RETURN_INDEX = "MISSING_TOTAL_RETURN_INDEX"
    INVALID_MARKET_DATA = "INVALID_MARKET_DATA"
    MISSING_CLOSE = "MISSING_CLOSE"
    MISSING_VOLUME = "MISSING_VOLUME"
    MISSING_TURNOVER = "MISSING_TURNOVER"
    UNSUPPORTED_MARKET = "UNSUPPORTED_MARKET"


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: float
    source: str
    observed_at: datetime


class MarketBar(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trade_date: date
    close: float
    high: float
    low: float
    volume: float
    turnover: float
    source: str
    observed_at: datetime


class IndexObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observation_date: date
    value: float
    source: str
    observed_at: datetime


class CandidateSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str
    instrument_id: str
    market: Market
    identity_verified: bool
    status: InstrumentStatus
    quote: Observation | None = None
    order_book_depth: Observation | None = None
    bars: list[MarketBar] = Field(default_factory=list)
    real_net_flow: Observation | None = None
    nav_per_unit: Observation | None = None
    underlying_bars: list[MarketBar] = Field(default_factory=list)
    total_return_index: list[IndexObservation] = Field(default_factory=list)


class MarketEligibilityPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    max_data_age: timedelta = timedelta(days=2)


class EligibilityPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    by_market: dict[Market, MarketEligibilityPolicy] = Field(
        default_factory=lambda: {
            Market.EQUITY: MarketEligibilityPolicy(max_data_age=timedelta(days=2)),
            Market.GOLD_FUND: MarketEligibilityPolicy(max_data_age=timedelta(days=4)),
            Market.FIXED_INCOME: MarketEligibilityPolicy(max_data_age=timedelta(days=4)),
        }
    )
    minimum_bars: int = 20


class QuarantinedSymbol(BaseModel):
    symbol: str
    instrument_id: str
    market: Market | None
    reason_codes: list[QuarantineReason]


class EligibilityResult(BaseModel):
    eligible_symbols: list[str]
    quarantined_symbols: list[QuarantinedSymbol]


class ScoreComponent(BaseModel):
    raw_value: float
    normalized_score: float = Field(ge=0, le=100)
    weight: float = Field(ge=0, le=1)
    source: str
    observed_at: datetime
    validation_status: str = "VALIDATED"


class SourceProvenance(BaseModel):
    source: str
    observed_at: datetime
    validation_status: str = "VALIDATED"


class DataProvenance(BaseModel):
    validation_status: str
    sources: dict[str, SourceProvenance]


class RankedOpportunity(BaseModel):
    schema_version: str = "1.0"
    symbol: str
    instrument_id: str
    market: Market
    rank: int = Field(ge=1)
    composite_score: float = Field(ge=0, le=100)
    confidence: ConfidenceLevel
    score_breakdown: dict[str, ScoreComponent]
    data_provenance: DataProvenance
    invalidation_triggers: list[str]


class RankingResult(BaseModel):
    ranked_opportunities: list[RankedOpportunity]
    quarantined_symbols: list[QuarantinedSymbol]


def _aware(value: datetime) -> bool:
    return value.tzinfo is not None and value.utcoffset() is not None


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _candidate_datetimes(candidate: CandidateSnapshot) -> tuple[list[datetime], list[datetime]]:
    """Return every timestamp for validity checks and only current points for freshness.

    Historical bars are expected to be older than the freshness window; only
    each time series' latest dated observation is a currentness requirement.
    """
    all_times: list[datetime] = []
    current_times: list[datetime] = []
    for observation in (candidate.quote, candidate.order_book_depth, candidate.real_net_flow, candidate.nav_per_unit):
        if observation is not None:
            all_times.append(observation.observed_at)
            current_times.append(observation.observed_at)
    all_times.extend(bar.observed_at for bar in candidate.bars)
    all_times.extend(bar.observed_at for bar in candidate.underlying_bars)
    all_times.extend(item.observed_at for item in candidate.total_return_index)
    for series, key in (
        (candidate.bars, lambda row: row.trade_date),
        (candidate.underlying_bars, lambda row: row.trade_date),
        (candidate.total_return_index, lambda row: row.observation_date),
    ):
        if series:
            current_times.append(max(series, key=key).observed_at)
    return all_times, current_times


def _reasons(candidate: CandidateSnapshot, now: datetime, policy: EligibilityPolicy) -> set[QuarantineReason]:
    reasons: set[QuarantineReason] = set()
    if not candidate.symbol.strip() or not candidate.instrument_id.strip():
        reasons.add(QuarantineReason.MISSING_IDENTITY)
    if not candidate.identity_verified:
        reasons.add(QuarantineReason.IDENTITY_MISMATCH)
    if candidate.status == InstrumentStatus.HALTED:
        reasons.add(QuarantineReason.HALTED)
    elif candidate.status == InstrumentStatus.PROHIBITED:
        reasons.add(QuarantineReason.PROHIBITED)
    elif candidate.status == InstrumentStatus.UNKNOWN:
        reasons.add(QuarantineReason.UNKNOWN_STATUS)

    if candidate.quote is None:
        reasons.add(QuarantineReason.MISSING_QUOTE)
    if candidate.order_book_depth is None:
        reasons.add(QuarantineReason.MISSING_DEPTH)
    elif _finite(candidate.order_book_depth.value) and candidate.order_book_depth.value <= 0:
        reasons.add(QuarantineReason.NO_MARKET_DEPTH)
    if len(candidate.bars) < policy.minimum_bars:
        reasons.add(QuarantineReason.MISSING_MARKET_DATA)

    if candidate.market == Market.EQUITY and candidate.real_net_flow is None:
        reasons.add(QuarantineReason.MISSING_REAL_FLOW)
    if candidate.market == Market.GOLD_FUND:
        if candidate.nav_per_unit is None:
            reasons.add(QuarantineReason.MISSING_NAV)
        if len(candidate.underlying_bars) < policy.minimum_bars:
            reasons.add(QuarantineReason.MISSING_UNDERLYING_DATA)
    if candidate.market == Market.FIXED_INCOME and len(candidate.total_return_index) < policy.minimum_bars:
        reasons.add(QuarantineReason.MISSING_TOTAL_RETURN_INDEX)

    observed_values: list[tuple[float, datetime]] = []
    for obs in (candidate.quote, candidate.order_book_depth, candidate.real_net_flow, candidate.nav_per_unit):
        if obs is not None:
            if not _finite(obs.value):
                reasons.add(QuarantineReason.INVALID_NUMERIC_DATA)
            else:
                observed_values.append((obs.value, obs.observed_at))
            if not obs.source.strip():
                reasons.add(QuarantineReason.INVALID_MARKET_DATA)
            if obs is candidate.quote or obs is candidate.nav_per_unit:
                if _finite(obs.value) and obs.value <= 0:
                    reasons.add(QuarantineReason.INVALID_MARKET_DATA)
    for bar in [*candidate.bars, *candidate.underlying_bars]:
        if not all(_finite(value) for value in (bar.close, bar.high, bar.low, bar.volume, bar.turnover)):
            reasons.add(QuarantineReason.INVALID_NUMERIC_DATA)
        elif (
            bar.close <= 0
            or bar.low <= 0
            or bar.high < bar.low
            or not bar.low <= bar.close <= bar.high
            or bar.volume < 0
            or bar.turnover < 0
        ):
            reasons.add(QuarantineReason.INVALID_MARKET_DATA)
        if not bar.source.strip():
            reasons.add(QuarantineReason.INVALID_MARKET_DATA)
    for item in candidate.total_return_index:
        if not _finite(item.value) or item.value <= 0:
            reasons.add(QuarantineReason.INVALID_NUMERIC_DATA)
        if not item.source.strip():
            reasons.add(QuarantineReason.INVALID_MARKET_DATA)

    all_times, current_times = _candidate_datetimes(candidate)
    if any(not _aware(value) for value in all_times) or not _aware(now):
        reasons.add(QuarantineReason.INVALID_TIMESTAMP)
    else:
        for value in current_times:
            if value > now or now - value > policy.by_market[candidate.market].max_data_age:
                reason = (
                    QuarantineReason.STALE_QUOTE
                    if candidate.quote and value == candidate.quote.observed_at
                    else QuarantineReason.STALE_MARKET_DATA
                )
                reasons.add(reason)
    return reasons


def filter_eligible(
    candidates: list[CandidateSnapshot],
    *,
    now: datetime,
    policy: EligibilityPolicy | None = None,
) -> EligibilityResult:
    """Validate point-in-time candidates and quarantine every conflicting identity."""
    policy = policy or EligibilityPolicy()
    findings = [_reasons(candidate, now, policy) for candidate in candidates]
    identifiers = Counter((row.market, row.instrument_id.strip()) for row in candidates if row.instrument_id.strip())
    symbols = Counter((row.market, row.symbol.strip()) for row in candidates if row.symbol.strip())
    for index, row in enumerate(candidates):
        if identifiers[(row.market, row.instrument_id.strip())] > 1 or symbols[(row.market, row.symbol.strip())] > 1:
            findings[index].add(QuarantineReason.DUPLICATE_IDENTITY)
    quarantined = [
        QuarantinedSymbol(
            symbol=row.symbol,
            instrument_id=row.instrument_id,
            market=row.market,
            reason_codes=sorted(findings[index], key=lambda reason: reason.value),
        )
        for index, row in enumerate(candidates)
        if findings[index]
    ]
    eligible = [row.symbol for index, row in enumerate(candidates) if not findings[index]]
    return EligibilityResult(eligible_symbols=eligible, quarantined_symbols=quarantined)


def _clamp(value: float) -> float:
    return min(100.0, max(0.0, value))


def _source_label(*sources: str) -> str:
    return "+".join(dict.fromkeys(source for source in sources if source))


def _unit(value: float, scale: float, *, invert: bool = False) -> float:
    result = 50.0 + 50.0 * math.tanh(value / scale)
    return 100.0 - result if invert else result


def _pct_change(values: list[float]) -> float:
    if len(values) < 2 or values[0] == 0:
        return 0.0
    return values[-1] / values[0] - 1.0


def _volatility(values: list[float]) -> float:
    returns = [values[i] / values[i - 1] - 1.0 for i in range(1, len(values)) if values[i - 1] != 0]
    if len(returns) < 2:
        return 0.0
    mean = sum(returns) / len(returns)
    return math.sqrt(sum((item - mean) ** 2 for item in returns) / (len(returns) - 1))


def _correlation(left: list[float], right: list[float]) -> float:
    size = min(len(left), len(right))
    a, b = left[-size:], right[-size:]
    ra = [a[i] / a[i - 1] - 1 for i in range(1, size) if a[i - 1] != 0]
    rb = [b[i] / b[i - 1] - 1 for i in range(1, size) if b[i - 1] != 0]
    size = min(len(ra), len(rb))
    if size < 2:
        return 0.0
    ra, rb = ra[-size:], rb[-size:]
    ma, mb = sum(ra) / size, sum(rb) / size
    denom = math.sqrt(sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb))
    return sum((x - ma) * (y - mb) for x, y in zip(ra, rb, strict=True)) / denom if denom else 0.0


def _metric(candidate: CandidateSnapshot, key: str) -> tuple[float, float, str, datetime]:
    bars = sorted(candidate.bars, key=lambda row: row.trade_date)
    closes = [bar.close for bar in bars]
    last = bars[-1]
    obs = candidate.quote or Observation(value=last.close, source=last.source, observed_at=last.observed_at)
    turnover_avg = sum(bar.turnover for bar in bars[-20:]) / min(20, len(bars))
    depth = candidate.order_book_depth
    liquidity = (depth.value if depth else 0.0) + turnover_avg
    momentum = _pct_change(closes[-21:])
    volume_avg = sum(bar.volume for bar in bars[-20:]) / min(20, len(bars))
    volume_ratio = last.volume / volume_avg if volume_avg else 0.0
    recent_high = max(bar.high for bar in bars[-20:])
    recent_low = min(bar.low for bar in bars[-20:])
    support_resistance = min((obs.value - recent_low) / max(recent_high - recent_low, 1e-12), 1.0)
    if key == "liquidity":
        return (
            liquidity,
            _unit(math.log1p(max(0.0, liquidity)) - math.log(100_000), 2.0),
            _source_label(last.source, depth.source if depth else obs.source),
            min(last.observed_at, (depth or obs).observed_at),
        )
    if key == "momentum":
        return momentum, _unit(momentum, 0.08), last.source, last.observed_at
    if key == "real_money_flow":
        flow = candidate.real_net_flow
        assert flow is not None
        return flow.value, _unit(flow.value / max(turnover_avg, 1.0), 0.1), flow.source, flow.observed_at
    if key == "volume_confirmation":
        return volume_ratio, _unit(volume_ratio - 1.0, 0.8), last.source, last.observed_at
    if key == "support_resistance":
        return support_resistance, _unit(support_resistance - 0.5, 0.3), last.source, last.observed_at
    if key == "return_to_volatility":
        volatility = _volatility(closes[-21:])
        raw = momentum / max(volatility, 1e-9)
        return raw, _unit(raw, 5.0), last.source, last.observed_at
    if key == "nav_premium":
        nav = candidate.nav_per_unit
        assert nav is not None
        premium = (obs.value / nav.value - 1.0) * 100.0
        return (
            premium,
            100.0 * math.exp(-abs(premium) / 5.0),
            _source_label(obs.source, nav.source),
            min(obs.observed_at, nav.observed_at),
        )
    if key == "underlying_correlation":
        underlying = sorted(candidate.underlying_bars, key=lambda row: row.trade_date)
        corr = _correlation(closes, [row.close for row in underlying])
        source = _source_label(
            *(bar.source for bar in bars[-21:]),
            *(bar.source for bar in underlying[-21:]),
        )
        observed_at = min(last.observed_at, underlying[-1].observed_at)
        return corr, _clamp((corr + 1.0) * 50.0), source, observed_at
    if key == "effective_annual_yield":
        index = sorted(candidate.total_return_index, key=lambda row: row.observation_date)
        first, final = index[0], index[-1]
        days = (final.observation_date - first.observation_date).days
        annual_yield = (final.value / first.value) ** (365.0 / days) - 1.0 if days > 0 else 0.0
        return annual_yield, _unit(annual_yield, 0.1), final.source, final.observed_at
    if key == "nav_volatility":
        index = sorted(candidate.total_return_index, key=lambda row: row.observation_date)
        volatility = _volatility([row.value for row in index]) * math.sqrt(252)
        return volatility, _unit(volatility, 0.05, invert=True), index[-1].source, index[-1].observed_at
    raise KeyError(key)


_WEIGHTS: dict[Market, dict[str, float]] = {
    Market.EQUITY: {
        "liquidity": 0.18,
        "momentum": 0.20,
        "real_money_flow": 0.20,
        "volume_confirmation": 0.12,
        "support_resistance": 0.12,
        "return_to_volatility": 0.18,
    },
    Market.GOLD_FUND: {
        "nav_premium": 0.25,
        "underlying_correlation": 0.18,
        "liquidity": 0.18,
        "momentum": 0.19,
        "return_to_volatility": 0.20,
    },
    Market.FIXED_INCOME: {
        "effective_annual_yield": 0.35,
        "nav_volatility": 0.25,
        "liquidity": 0.15,
        "momentum": 0.10,
        "return_to_volatility": 0.15,
    },
}


def _rank_one(candidate: CandidateSnapshot, rank: int) -> RankedOpportunity:
    weights = _WEIGHTS[candidate.market]
    components: dict[str, ScoreComponent] = {}
    sources: dict[str, SourceProvenance] = {}
    for key, weight in weights.items():
        raw, score, source, observed_at = _metric(candidate, key)
        components[key] = ScoreComponent(
            raw_value=raw,
            normalized_score=_clamp(score),
            weight=weight,
            source=source,
            observed_at=observed_at,
        )
        sources[key] = SourceProvenance(source=source, observed_at=observed_at)
    composite = sum(component.normalized_score * component.weight for component in components.values())
    evidence_count = len(candidate.bars)
    confidence = (
        ConfidenceLevel.HIGH
        if evidence_count >= 30
        else ConfidenceLevel.MEDIUM
        if evidence_count >= 20
        else ConfidenceLevel.LOW
    )
    return RankedOpportunity(
        symbol=candidate.symbol,
        instrument_id=candidate.instrument_id,
        market=candidate.market,
        rank=rank,
        composite_score=round(_clamp(composite), 6),
        confidence=confidence,
        score_breakdown=components,
        data_provenance=DataProvenance(validation_status="VALIDATED", sources=sources),
        invalidation_triggers=[
            "identity_or_instrument_status_changes",
            "quote_or_required_market_data_becomes_stale",
            "required_source_validation_fails",
        ],
    )


def rank_opportunities(
    candidates: list[CandidateSnapshot],
    *,
    now: datetime,
    policy: EligibilityPolicy | None = None,
) -> RankingResult:
    """Return independently ranked market groups with stable tie-breaking."""
    eligibility = filter_eligible(candidates, now=now, policy=policy)
    quarantined_keys = {(row.market, row.symbol, row.instrument_id) for row in eligibility.quarantined_symbols}
    eligible = [row for row in candidates if (row.market, row.symbol, row.instrument_id) not in quarantined_keys]
    ranked: list[RankedOpportunity] = []
    for market in Market:
        group = [_rank_one(row, 1) for row in eligible if row.market == market]
        group.sort(key=lambda row: (-row.composite_score, row.symbol.casefold(), row.symbol, row.instrument_id))
        ranked.extend(row.model_copy(update={"rank": index}) for index, row in enumerate(group, 1))
    return RankingResult(ranked_opportunities=ranked, quarantined_symbols=eligibility.quarantined_symbols)
