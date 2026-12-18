"""Read-only mapping from the existing market-data ORM records to ranking inputs.

No writer, ORM mutation, default financial value, or provider call lives here.
Date-only official NAV/real-legal records are represented at Tehran-local
midnight, the earliest instant covered by their date, for conservative freshness.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.fund import FundModel
from models.fund_enterprise import FundNavHistoryModel
from models.instrument_master import InstrumentMasterModel
from models.market_data import DailyRealLegalModel, SymbolModel
from models.quote import QuoteModel
from temce.ranking import (
    CandidateSnapshot,
    EligibilityPolicy,
    IndexObservation,
    InstrumentStatus,
    Market,
    MarketBar,
    MarketEligibilityPolicy,
    Observation,
    QuarantinedSymbol,
    QuarantineReason,
    filter_eligible,
)

_TEHRAN = ZoneInfo("Asia/Tehran")


@dataclass(frozen=True)
class RankingSourceSnapshot:
    """Already-read rows grouped by canonical instrument/fund identity.

    This is also the seam used by adapter tests: tests supply ORM-shaped mock
    records and never connect to a database.
    """

    instruments: Sequence[Any]
    quotes_by_instrument: Mapping[str, Sequence[Any]]
    funds: Sequence[Any] = ()
    underlying_instruments_by_id: Mapping[str, Any] = field(default_factory=dict)
    nav_history_by_fund: Mapping[str, Sequence[Any]] = field(default_factory=dict)
    real_flows_by_instrument: Mapping[str, Sequence[Any]] = field(default_factory=dict)
    underlying_quotes_by_instrument: Mapping[str, Sequence[Any]] = field(default_factory=dict)
    total_return_index_by_instrument: Mapping[str, Sequence[Any]] = field(default_factory=dict)


@dataclass(frozen=True)
class RankingInputBatch:
    candidates: list[CandidateSnapshot]
    quarantined_symbols: list[QuarantinedSymbol]
    eligibility_policy: EligibilityPolicy


def default_eligibility_policy() -> EligibilityPolicy:
    """Use shorter equity quote age and market-close NAV windows for funds."""
    return EligibilityPolicy(
        by_market={
            Market.EQUITY: MarketEligibilityPolicy(max_data_age=timedelta(days=2)),
            Market.GOLD_FUND: MarketEligibilityPolicy(max_data_age=timedelta(days=4)),
            Market.FIXED_INCOME: MarketEligibilityPolicy(max_data_age=timedelta(days=4)),
        }
    )


def _attr(row: Any, name: str, default: Any = None) -> Any:
    return row.get(name, default) if isinstance(row, Mapping) else getattr(row, name, default)


def _market_value(raw: Any) -> Market | None:
    if raw is None:
        return None
    value = str(getattr(raw, "value", raw)).strip().casefold().replace("-", "_").replace(" ", "_")
    if value in {"equity", "stock", "shares", "share", "سهام", "بورس", "فرابورس", "otc"}:
        return Market.EQUITY
    if value in {"gold_fund", "gold", "gold_etf", "طلا", "صندوق_طلا", "صندوق_های_طلا"}:
        return Market.GOLD_FUND
    if value in {
        "fixed_income",
        "fixedincome",
        "bond",
        "bonds",
        "درآمد_ثابت",
        "صندوق_درآمد_ثابت",
    }:
        return Market.FIXED_INCOME
    return None


def _market_for(instrument: Any, fund: Any | None) -> Market | None:
    metadata = _attr(instrument, "metadata_json") or {}
    if not isinstance(metadata, Mapping):
        metadata = {}
    explicit_market = metadata.get("ranking_market")
    if explicit_market is not None and str(explicit_market).strip():
        return _market_value(explicit_market)
    candidates = (
        metadata.get("asset_class"),
        _attr(fund, "fund_type"),
        _attr(instrument, "market"),
    )
    for raw in candidates:
        market = _market_value(raw)
        if market is not None:
            return market
    return None


def _status_for(instrument: Any, quote: Any | None) -> InstrumentStatus:
    raw = _attr(quote, "execution_status") if quote is not None else None
    if raw is None:
        raw = _attr(instrument, "state")
    if raw is None:
        return InstrumentStatus.UNKNOWN
    value = str(getattr(raw, "value", raw)).strip().casefold()
    if value in {"active", "open", "trading", "1", "فعال", "مجاز"}:
        return InstrumentStatus.ACTIVE
    if value in {"halted", "suspended", "stopped", "متوقف", "ممنوع_متوقف"}:
        return InstrumentStatus.HALTED
    if value in {"prohibited", "banned", "ممنوع"}:
        return InstrumentStatus.PROHIBITED
    return InstrumentStatus.UNKNOWN


def _trade_date(row: Any) -> date | None:
    value = _attr(row, "gregorian_date") or _attr(row, "trade_date") or _attr(row, "date")
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            return None
        # Reject non-ISO dates; Jalali strings must not be parsed as Gregorian.
        return parsed if len(value) == 10 and value[4] == "-" and value[7] == "-" else None
    return None


def _trade_time(row: Any) -> time | None:
    value = _attr(row, "time")
    if isinstance(value, datetime):
        return value.timetz().replace(tzinfo=None)
    if isinstance(value, time):
        return value.replace(tzinfo=None)
    if not isinstance(value, str):
        return None
    text = value.strip()
    for fmt in ("%H:%M:%S", "%H:%M", "%H%M%S"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    return None


def _quote_observed_at(row: Any) -> datetime | None:
    day, clock = _trade_date(row), _trade_time(row)
    return datetime.combine(day, clock, tzinfo=_TEHRAN).astimezone(UTC) if day and clock else None


def _date_observed_at(value: Any) -> datetime | None:
    """Conservative instant for date-only official daily source records."""
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            return None
        return value.astimezone(UTC)
    if isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=_TEHRAN).astimezone(UTC)
    return None


def _numeric(row: Any, name: str) -> float | None:
    value = _attr(row, name)
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _source(row: Any, default: str = "") -> str:
    value = _attr(row, "data_source") or _attr(row, "source")
    return str(value).strip() if value is not None else default


def _quarantine(
    instrument: Any,
    market: Market | None,
    reasons: set[QuarantineReason],
) -> QuarantinedSymbol:
    return QuarantinedSymbol(
        symbol=str(_attr(instrument, "l18") or _attr(instrument, "symbol") or ""),
        instrument_id=str(_attr(instrument, "id") or _attr(instrument, "instrument_id") or ""),
        market=market,
        reason_codes=sorted(reasons, key=lambda item: item.value),
    )


def _map_bars(
    rows: Sequence[Any],
    instrument: Any,
    market: Market,
    *,
    lookback: int,
) -> tuple[list[MarketBar], set[QuarantineReason]]:
    mapped: list[MarketBar] = []
    reasons: set[QuarantineReason] = set()
    symbol = str(_attr(instrument, "l18") or "")
    instrument_id = str(_attr(instrument, "id") or "")
    daily_rows = [row for row in rows if _attr(row, "timeframe", "1d") == "1d"]
    selected_by_day: dict[date, tuple[time, str, Any]] = {}
    for row in daily_rows:
        if str(_attr(row, "instrument_id") or "") != instrument_id or str(_attr(row, "symbol") or "") != symbol:
            reasons.add(QuarantineReason.IDENTITY_MISMATCH)
            continue
        trade_day = _trade_date(row)
        clock = _trade_time(row)
        if trade_day is None or clock is None:
            reasons.add(QuarantineReason.INVALID_TIMESTAMP)
            continue
        created_at = str(_attr(row, "created_at") or "")
        current = selected_by_day.get(trade_day)
        if current is None or (clock, created_at) > (current[0], current[1]):
            selected_by_day[trade_day] = (clock, created_at, row)
    for trade_day, (_, _, row) in sorted(selected_by_day.items()):
        observed_at = _quote_observed_at(row)
        if observed_at is None:
            reasons.add(QuarantineReason.INVALID_TIMESTAMP)
            continue
        close = _numeric(row, "price_close")
        high = _numeric(row, "price_high")
        low = _numeric(row, "price_low")
        volume = _numeric(row, "volume")
        turnover = _numeric(row, "value")
        if close is None:
            reasons.add(QuarantineReason.MISSING_CLOSE)
        if high is None or low is None:
            reasons.add(QuarantineReason.INVALID_MARKET_DATA)
        if volume is None:
            reasons.add(QuarantineReason.MISSING_VOLUME)
        if turnover is None:
            reasons.add(QuarantineReason.MISSING_TURNOVER)
        source = _source(row)
        if not source:
            reasons.add(QuarantineReason.INVALID_MARKET_DATA)
        if any(value is None for value in (close, high, low, volume, turnover)) or not source:
            continue
        mapped.append(
            MarketBar(
                trade_date=trade_day,
                close=close,
                high=high,
                low=low,
                volume=volume,
                turnover=turnover,
                source=source,
                observed_at=observed_at,
            )
        )
    mapped.sort(key=lambda item: item.trade_date)
    return mapped[-lookback:], reasons


def _map_flow(rows: Sequence[Any], latest_day: date) -> Observation | None:
    dated_rows = [(row, _trade_date(row)) for row in rows]
    eligible_rows = [(row, day) for row, day in dated_rows if day is not None and day <= latest_day]
    if not eligible_rows:
        return None
    freshest_day = max(day for _, day in eligible_rows)
    matches = [row for row, day in eligible_rows if day == freshest_day]
    if len(matches) != 1:
        return None
    row = matches[0]
    buy = _numeric(row, "real_buy_value")
    sell = _numeric(row, "real_sell_value")
    observed_at = _date_observed_at(freshest_day)
    if buy is None or sell is None or observed_at is None:
        return None
    source = _source(row, "daily_real_legal")
    return Observation(value=buy - sell, source=source, observed_at=observed_at)


def _map_nav(rows: Sequence[Any]) -> Observation | None:
    if not rows:
        return None
    dated = [(row, _trade_date(row) or _attr(row, "nav_date")) for row in rows]
    dated = [(row, day) for row, day in dated if isinstance(day, date)]
    if not dated:
        return None
    latest_day = max(day for _, day in dated)
    latest = [row for row, day in dated if day == latest_day]
    if len(latest) != 1:
        return None
    row = latest[0]
    nav = _numeric(row, "nav_statistical")
    observed_at = _date_observed_at(latest_day)
    source = _source(row)
    if nav is None or observed_at is None or not source:
        return None
    return Observation(value=nav, source=source, observed_at=observed_at)


def _map_index(rows: Sequence[Any]) -> list[IndexObservation]:
    result: list[IndexObservation] = []
    for row in rows:
        observation_date = _attr(row, "observation_date") or _attr(row, "trade_date")
        if not isinstance(observation_date, date):
            continue
        value = _numeric(row, "value")
        observed_at = _attr(row, "observed_at")
        source = _source(row)
        if value is None or not isinstance(observed_at, datetime) or not source:
            continue
        result.append(
            IndexObservation(
                observation_date=observation_date,
                value=value,
                source=source,
                observed_at=observed_at,
            )
        )
    result.sort(key=lambda item: item.observation_date)
    return result


def build_ranking_inputs_from_snapshot(
    snapshot: RankingSourceSnapshot,
    *,
    now: datetime,
    policy: EligibilityPolicy | None = None,
    gold_underlying_instrument_ids: Mapping[str, str] | None = None,
    bar_lookback: int = 60,
) -> RankingInputBatch:
    """Build only fully eligible CandidateSnapshots; quarantine everything else.

    ``gold_underlying_instrument_ids`` is an explicit mapping from a gold fund's
    canonical instrument id to the canonical instrument id of its underlying
    benchmark. No name/symbol heuristics are used to choose the benchmark.
    """
    if bar_lookback < 20:
        raise ValueError("bar_lookback must be at least 20 to satisfy ranking requirements")
    policy = policy or default_eligibility_policy()
    gold_underlying_instrument_ids = gold_underlying_instrument_ids or {}
    funds_by_id: dict[str, list[Any]] = defaultdict(list)
    for fund in snapshot.funds:
        fund_id = str(_attr(fund, "instrument_id") or "")
        if fund_id:
            funds_by_id[fund_id].append(fund)

    candidates: list[CandidateSnapshot] = []
    quarantined: list[QuarantinedSymbol] = []
    for instrument in snapshot.instruments:
        instrument_id = str(_attr(instrument, "id") or "")
        matching_funds = funds_by_id.get(instrument_id, [])
        fund = matching_funds[0] if len(matching_funds) == 1 else None
        market = _market_for(instrument, fund)
        if market is None:
            quarantined.append(_quarantine(instrument, None, {QuarantineReason.UNSUPPORTED_MARKET}))
            continue
        if len(matching_funds) > 1:
            quarantined.append(_quarantine(instrument, market, {QuarantineReason.DUPLICATE_IDENTITY}))
            continue
        reasons: set[QuarantineReason] = set()
        symbol = str(_attr(instrument, "l18") or "")
        isin = str(_attr(instrument, "isin") or "").strip()
        source = _source(instrument)
        identity_verified = (
            bool(instrument_id and symbol and isin)
            and str(_attr(instrument, "completeness_status") or "").casefold() == "complete"
        )
        if not identity_verified:
            reasons.add(QuarantineReason.MISSING_IDENTITY)
        if not source:
            reasons.add(QuarantineReason.INVALID_MARKET_DATA)

        raw_quotes = snapshot.quotes_by_instrument.get(instrument_id, ())
        bars, bar_reasons = _map_bars(raw_quotes, instrument, market, lookback=bar_lookback)
        reasons.update(bar_reasons)
        if reasons:
            quarantined.append(_quarantine(instrument, market, reasons))
            continue
        daily_quotes = [row for row in raw_quotes if _attr(row, "timeframe", "1d") == "1d"]
        latest_quote_row = max(
            daily_quotes,
            key=lambda row: (
                _trade_date(row) or date.min,
                _trade_time(row) or time.min,
                str(_attr(row, "created_at") or ""),
            ),
            default=None,
        )
        if latest_quote_row is None or not bars:
            # Let the shared eligibility filter return its standard missing-data reasons.
            latest_quote_row = None
        quote = None
        depth = None
        status = _status_for(instrument, latest_quote_row)
        if latest_quote_row is not None:
            observed_at = _quote_observed_at(latest_quote_row)
            close = _numeric(latest_quote_row, "price_close")
            quote_source = _source(latest_quote_row)
            if observed_at is not None and close is not None and quote_source:
                quote = Observation(value=close, source=quote_source, observed_at=observed_at)
            bid_price = _numeric(latest_quote_row, "bid_price")
            bid_volume = _numeric(latest_quote_row, "bid_volume")
            ask_price = _numeric(latest_quote_row, "ask_price")
            ask_volume = _numeric(latest_quote_row, "ask_volume")
            if all(value is not None and value > 0 for value in (bid_price, bid_volume, ask_price, ask_volume)):
                assert (
                    bid_price is not None
                    and bid_volume is not None
                    and ask_price is not None
                    and ask_volume is not None
                )
                depth = (
                    Observation(
                        value=bid_price * bid_volume + ask_price * ask_volume,
                        source=quote_source,
                        observed_at=observed_at,
                    )
                    if observed_at is not None
                    else None
                )
        else:
            status = _status_for(instrument, None)

        latest_day = bars[-1].trade_date if bars else date.min
        flow = _map_flow(snapshot.real_flows_by_instrument.get(instrument_id, ()), latest_day)
        nav = None
        underlying_bars: list[MarketBar] = []
        if market == Market.GOLD_FUND:
            fund_id = str(_attr(fund, "id") or "") if fund is not None else ""
            nav = _map_nav(snapshot.nav_history_by_fund.get(fund_id, ()))
            underlying_id = gold_underlying_instrument_ids.get(instrument_id)
            if underlying_id:
                underlying_instrument = snapshot.underlying_instruments_by_id.get(underlying_id)
                if underlying_instrument is None:
                    underlying_instrument = next(
                        (row for row in snapshot.instruments if str(_attr(row, "id") or "") == underlying_id),
                        None,
                    )
                # Underlying quote symbols are validated against their canonical master row.
                if underlying_instrument is not None:
                    underlying_bars, underlying_reasons = _map_bars(
                        snapshot.underlying_quotes_by_instrument.get(underlying_id, ()),
                        underlying_instrument,
                        market,
                        lookback=bar_lookback,
                    )
                    if underlying_reasons:
                        reasons.update(underlying_reasons)
            if reasons:
                quarantined.append(_quarantine(instrument, market, reasons))
                continue
        total_return_index = _map_index(snapshot.total_return_index_by_instrument.get(instrument_id, ()))
        candidates.append(
            CandidateSnapshot(
                symbol=symbol,
                instrument_id=instrument_id,
                market=market,
                identity_verified=identity_verified,
                status=status,
                quote=quote,
                order_book_depth=depth,
                bars=bars,
                real_net_flow=flow,
                nav_per_unit=nav,
                underlying_bars=underlying_bars,
                total_return_index=total_return_index,
            )
        )

    # Shared core validation supplies consistent market-specific freshness and
    # missing-input quarantine reasons before any candidate reaches scoring.
    eligibility = filter_eligible(candidates, now=now, policy=policy)
    rejected = {(row.market, row.symbol, row.instrument_id) for row in eligibility.quarantined_symbols}
    eligible_candidates = [
        candidate
        for candidate in candidates
        if (candidate.market, candidate.symbol, candidate.instrument_id) not in rejected
    ]
    quarantined.extend(eligibility.quarantined_symbols)
    quarantined.sort(key=lambda row: (str(row.market or ""), row.symbol, row.instrument_id))
    return RankingInputBatch(
        candidates=eligible_candidates,
        quarantined_symbols=quarantined,
        eligibility_policy=policy,
    )


class SqlAlchemyRankingSnapshotReader:
    """Bounded SELECT-only reader for the repository's canonical ORM models."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        candidate_limit: int = 2000,
        history_bars: int = 60,
        gold_underlying_instrument_ids: Mapping[str, str] | None = None,
    ) -> None:
        if candidate_limit < 1 or history_bars < 20:
            raise ValueError("candidate_limit must be positive and history_bars must be at least 20")
        self._session = session
        self._candidate_limit = candidate_limit
        self._history_bars = history_bars
        self.gold_underlying_instrument_ids = dict(gold_underlying_instrument_ids or {})

    async def _all(self, statement: Any) -> list[Any]:
        result = await self._session.execute(statement)
        return list(result.scalars().all())

    async def load_snapshot(self, *, now: datetime) -> RankingSourceSnapshot:
        instruments = await self._all(
            select(InstrumentMasterModel).order_by(InstrumentMasterModel.id).limit(self._candidate_limit)
        )
        instrument_ids = [str(row.id) for row in instruments if row.id]
        underlying_ids = list(dict.fromkeys(self.gold_underlying_instrument_ids.values()))
        underlying_instruments = []
        missing_underlying_ids = [value for value in underlying_ids if value not in instrument_ids]
        if missing_underlying_ids:
            underlying_instruments = await self._all(
                select(InstrumentMasterModel).where(InstrumentMasterModel.id.in_(missing_underlying_ids))
            )
        quote_ids = list(dict.fromkeys([*instrument_ids, *underlying_ids]))
        quote_rows: list[Any] = []
        if quote_ids:
            daily_latest = (
                select(
                    QuoteModel.id.label("id"),
                    QuoteModel.instrument_id.label("instrument_id"),
                    QuoteModel.gregorian_date.label("gregorian_date"),
                    func.row_number()
                    .over(
                        partition_by=(QuoteModel.instrument_id, QuoteModel.gregorian_date),
                        order_by=(QuoteModel.created_at.desc(), QuoteModel.id.desc()),
                    )
                    .label("day_rank"),
                )
                .where(
                    QuoteModel.instrument_id.in_(quote_ids),
                    QuoteModel.timeframe == "1d",
                    QuoteModel.gregorian_date.is_not(None),
                )
                .subquery()
            )
            ranked_quotes = (
                select(
                    daily_latest.c.id,
                    func.row_number()
                    .over(
                        partition_by=daily_latest.c.instrument_id,
                        order_by=daily_latest.c.gregorian_date.desc(),
                    )
                    .label("row_num"),
                )
                .where(daily_latest.c.day_rank == 1)
                .subquery()
            )
            quote_rows = await self._all(
                select(QuoteModel)
                .join(ranked_quotes, QuoteModel.id == ranked_quotes.c.id)
                .where(ranked_quotes.c.row_num <= self._history_bars)
                .order_by(QuoteModel.instrument_id, QuoteModel.gregorian_date, QuoteModel.time)
            )

        funds: list[Any] = []
        fund_ids: list[str] = []
        if instrument_ids:
            funds = await self._all(select(FundModel).where(FundModel.instrument_id.in_(instrument_ids)))
            fund_ids = [str(row.id) for row in funds if row.id]
        nav_rows: list[Any] = []
        if fund_ids:
            latest_navs = (
                select(
                    FundNavHistoryModel.id.label("id"),
                    func.row_number()
                    .over(
                        partition_by=FundNavHistoryModel.fund_id,
                        order_by=(FundNavHistoryModel.nav_date.desc(), FundNavHistoryModel.id.desc()),
                    )
                    .label("row_num"),
                )
                .where(FundNavHistoryModel.fund_id.in_(fund_ids))
                .subquery()
            )
            nav_rows = await self._all(
                select(FundNavHistoryModel)
                .join(latest_navs, FundNavHistoryModel.id == latest_navs.c.id)
                .where(latest_navs.c.row_num == 1)
            )

        symbol_rows: list[Any] = []
        if instrument_ids:
            symbol_rows = await self._all(select(SymbolModel).where(SymbolModel.instrument_id.in_(instrument_ids)))
        symbol_ids = [row.id for row in symbol_rows if row.id is not None]
        flow_rows: list[Any] = []
        if symbol_ids:
            recent_flows = (
                select(
                    DailyRealLegalModel.symbol_id.label("symbol_id"),
                    DailyRealLegalModel.trade_date.label("trade_date"),
                    func.row_number()
                    .over(
                        partition_by=DailyRealLegalModel.symbol_id,
                        order_by=DailyRealLegalModel.trade_date.desc(),
                    )
                    .label("row_num"),
                )
                .where(DailyRealLegalModel.symbol_id.in_(symbol_ids))
                .subquery()
            )
            flow_rows = await self._all(
                select(DailyRealLegalModel)
                .join(
                    recent_flows,
                    (DailyRealLegalModel.symbol_id == recent_flows.c.symbol_id)
                    & (DailyRealLegalModel.trade_date == recent_flows.c.trade_date),
                )
                .where(recent_flows.c.row_num <= self._history_bars)
                .order_by(DailyRealLegalModel.symbol_id, DailyRealLegalModel.trade_date)
            )

        quotes_by_instrument: dict[str, list[Any]] = defaultdict(list)
        for row in quote_rows:
            quotes_by_instrument[str(row.instrument_id)].append(row)
        nav_by_fund: dict[str, list[Any]] = defaultdict(list)
        for row in nav_rows:
            nav_by_fund[str(row.fund_id)].append(row)
        symbol_id_to_instrument = {row.id: str(row.instrument_id) for row in symbol_rows if row.instrument_id}
        flows_by_instrument: dict[str, list[Any]] = defaultdict(list)
        for row in flow_rows:
            instrument_id = symbol_id_to_instrument.get(row.symbol_id)
            if instrument_id:
                flows_by_instrument[instrument_id].append(row)
        return RankingSourceSnapshot(
            instruments=instruments,
            quotes_by_instrument=quotes_by_instrument,
            funds=funds,
            underlying_instruments_by_id={str(row.id): row for row in underlying_instruments if row.id},
            nav_history_by_fund=nav_by_fund,
            real_flows_by_instrument=flows_by_instrument,
            underlying_quotes_by_instrument={
                instrument_id: quotes_by_instrument.get(instrument_id, []) for instrument_id in underlying_ids
            },
            # No source table currently exposes a dated total-return index;
            # fixed-income records therefore remain quarantined until one is wired.
            total_return_index_by_instrument={},
        )
