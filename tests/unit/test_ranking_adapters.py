from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.sql import Select

from temce.ranking import EligibilityPolicy, Market, MarketEligibilityPolicy, QuarantineReason
from temce.ranking.adapters import RankingSourceSnapshot, build_ranking_inputs_from_snapshot

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
TEHRAN = ZoneInfo("Asia/Tehran")


def _master(*, market: str = "EQUITY", **overrides):
    values = {
        "id": "ins-1",
        "l18": "AAA",
        "isin": "IR0000000001",
        "market": "بورس",
        "state": "ACTIVE",
        "source": "fixture:instrument-master",
        "completeness_status": "complete",
        "metadata_json": {"ranking_market": market},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _quote_rows(*, symbol: str = "AAA", instrument_id: str = "ins-1", count: int = 25):
    first_day = NOW.date() - timedelta(days=count - 1)
    rows = []
    for index in range(count):
        close = 100.0 + index
        trade_day = first_day + timedelta(days=index)
        rows.append(
            SimpleNamespace(
                instrument_id=instrument_id,
                symbol=symbol,
                gregorian_date=trade_day,
                date=trade_day.isoformat(),
                time="14:30:00",
                timeframe="1d",
                price_close=close,
                price_high=close + 1.0,
                price_low=close - 1.0,
                volume=1000 + index,
                value=100_000.0 + index * 1000,
                bid_price=close - 0.5,
                bid_volume=1200,
                ask_price=close + 0.5,
                ask_volume=900,
                data_source="fixture:quotes",
                execution_status="ACTIVE",
            )
        )
    return rows


def _real_flow():
    return [
        SimpleNamespace(
            instrument_id="ins-1",
            symbol_id=7,
            trade_date=NOW.date(),
            real_buy_value=25_000.0,
            real_sell_value=9_500.0,
            data_source="fixture:daily-real-legal",
        )
    ]


def _snapshot(*, master=None, quotes=None, flows=None, **kwargs):
    return RankingSourceSnapshot(
        instruments=[master or _master()],
        quotes_by_instrument={"ins-1": quotes if quotes is not None else _quote_rows()},
        real_flows_by_instrument={"ins-1": flows if flows is not None else _real_flow()},
        **kwargs,
    )


def test_adapter_maps_existing_quote_and_real_flow_values_without_rewriting_them() -> None:
    batch = build_ranking_inputs_from_snapshot(_snapshot(), now=NOW)

    assert len(batch.candidates) == 1
    assert not batch.quarantined_symbols
    candidate = batch.candidates[0]
    assert candidate.market == Market.EQUITY
    assert candidate.instrument_id == "ins-1"
    assert candidate.bars[-1].close == 124.0
    assert candidate.bars[-1].volume == 1024.0
    assert candidate.bars[-1].turnover == 124_000.0
    assert candidate.quote.value == 124.0
    assert candidate.real_net_flow.value == 15_500.0
    assert candidate.quote.source == "fixture:quotes"
    assert candidate.real_net_flow.source == "fixture:daily-real-legal"


def test_latest_daily_snapshot_wins_when_repository_contains_multiple_rows_per_day() -> None:
    quotes = _quote_rows()
    duplicate = SimpleNamespace(**vars(quotes[-1]))
    duplicate.time = "15:00:00"
    duplicate.price_close = 125.0
    duplicate.price_high = 126.0
    duplicate.price_low = 124.0
    duplicate.value = 130_000.0
    quotes.append(duplicate)

    batch = build_ranking_inputs_from_snapshot(_snapshot(quotes=quotes), now=NOW)

    assert len(batch.candidates) == 1
    assert len(batch.candidates[0].bars) == 25
    assert batch.candidates[0].bars[-1].close == 125.0
    assert batch.candidates[0].bars[-1].turnover == 130_000.0


def test_historical_bars_are_allowed_but_latest_quote_must_meet_market_freshness() -> None:
    quotes = _quote_rows()
    quotes[-1].time = "08:00:00"
    policy = EligibilityPolicy(
        by_market={
            Market.EQUITY: MarketEligibilityPolicy(max_data_age=timedelta(hours=2)),
            Market.GOLD_FUND: MarketEligibilityPolicy(max_data_age=timedelta(days=4)),
            Market.FIXED_INCOME: MarketEligibilityPolicy(max_data_age=timedelta(days=4)),
        }
    )

    batch = build_ranking_inputs_from_snapshot(_snapshot(quotes=quotes), now=NOW, policy=policy)

    assert not batch.candidates
    assert QuarantineReason.STALE_QUOTE in batch.quarantined_symbols[0].reason_codes


def test_missing_turnover_is_quarantined_instead_of_replaced_with_close_times_volume() -> None:
    quotes = _quote_rows()
    quotes[-1].value = None

    batch = build_ranking_inputs_from_snapshot(_snapshot(quotes=quotes), now=NOW)

    assert not batch.candidates
    assert QuarantineReason.MISSING_TURNOVER in batch.quarantined_symbols[0].reason_codes


def test_quote_identity_disagreement_quarantines_instrument() -> None:
    batch = build_ranking_inputs_from_snapshot(_snapshot(quotes=_quote_rows(symbol="OTHER")), now=NOW)

    assert not batch.candidates
    assert QuarantineReason.IDENTITY_MISMATCH in batch.quarantined_symbols[0].reason_codes


def test_incomplete_instrument_master_identity_is_never_marked_verified() -> None:
    batch = build_ranking_inputs_from_snapshot(
        _snapshot(master=_master(completeness_status="partial", isin=None)), now=NOW
    )

    assert not batch.candidates
    assert QuarantineReason.MISSING_IDENTITY in batch.quarantined_symbols[0].reason_codes


def test_missing_real_flow_is_not_inferred_from_aggregate_trade_volume() -> None:
    batch = build_ranking_inputs_from_snapshot(_snapshot(flows=[]), now=NOW)

    assert not batch.candidates
    assert QuarantineReason.MISSING_REAL_FLOW in batch.quarantined_symbols[0].reason_codes


def test_stale_real_flow_is_quarantined_with_stale_reason_not_missing_reason() -> None:
    flows = _real_flow()
    flows[0].trade_date = NOW.date() - timedelta(days=3)

    batch = build_ranking_inputs_from_snapshot(_snapshot(flows=flows), now=NOW)

    assert not batch.candidates
    assert QuarantineReason.STALE_MARKET_DATA in batch.quarantined_symbols[0].reason_codes
    assert QuarantineReason.MISSING_REAL_FLOW not in batch.quarantined_symbols[0].reason_codes


def test_unclassified_market_is_explicitly_quarantined_not_assumed_equity() -> None:
    batch = build_ranking_inputs_from_snapshot(_snapshot(master=_master(market="UNCLASSIFIED")), now=NOW)

    assert not batch.candidates
    assert batch.quarantined_symbols[0].market is None
    assert QuarantineReason.UNSUPPORTED_MARKET in batch.quarantined_symbols[0].reason_codes


def test_gold_fund_requires_explicit_underlying_mapping_and_official_nav() -> None:
    nav = [SimpleNamespace(nav_date=NOW.date(), nav_statistical=98.0, data_source="fixture:official-nav")]
    fund = SimpleNamespace(id="fund-1", instrument_id="ins-1", fund_type="طلا")
    batch = build_ranking_inputs_from_snapshot(
        _snapshot(master=_master(market=""), funds=[fund], nav_history_by_fund={"fund-1": nav}),
        now=NOW,
    )

    assert not batch.candidates
    assert QuarantineReason.MISSING_UNDERLYING_DATA in batch.quarantined_symbols[0].reason_codes


def test_gold_fund_maps_only_explicit_canonical_underlying_and_nav_sources() -> None:
    fund = SimpleNamespace(id="fund-1", instrument_id="ins-1", fund_type="طلا")
    nav = [SimpleNamespace(nav_date=NOW.date(), nav_statistical=98.0, data_source="fixture:official-nav")]
    underlying_master = _master(market="EQUITY", id="gold-benchmark", l18="XAU", isin="IR0000000002")
    snapshot = _snapshot(
        master=_master(market=""),
        funds=[fund],
        nav_history_by_fund={"fund-1": nav},
        underlying_instruments_by_id={"gold-benchmark": underlying_master},
        underlying_quotes_by_instrument={"gold-benchmark": _quote_rows(symbol="XAU", instrument_id="gold-benchmark")},
    )

    batch = build_ranking_inputs_from_snapshot(
        snapshot,
        now=NOW,
        gold_underlying_instrument_ids={"ins-1": "gold-benchmark"},
    )

    assert not batch.quarantined_symbols
    assert len(batch.candidates) == 1
    candidate = batch.candidates[0]
    assert candidate.market == Market.GOLD_FUND
    assert candidate.nav_per_unit.value == 98.0
    assert candidate.nav_per_unit.source == "fixture:official-nav"
    assert len(candidate.underlying_bars) == 25
    assert candidate.underlying_bars[-1].close == 124.0


def test_fixed_income_without_an_explicit_total_return_index_is_quarantined() -> None:
    batch = build_ranking_inputs_from_snapshot(_snapshot(master=_master(market="FIXED_INCOME")), now=NOW)

    assert not batch.candidates
    assert QuarantineReason.MISSING_TOTAL_RETURN_INDEX in batch.quarantined_symbols[0].reason_codes


@pytest.mark.asyncio
async def test_sqlalchemy_reader_uses_select_only_statements() -> None:
    from temce.ranking.adapters import SqlAlchemyRankingSnapshotReader

    class EmptyResult:
        def scalars(self):
            return self

        def all(self):
            return []

    class ReadOnlySession:
        def __init__(self):
            self.statements = []

        async def execute(self, statement):
            self.statements.append(statement)
            return EmptyResult()

    session = ReadOnlySession()
    reader = SqlAlchemyRankingSnapshotReader(session)
    await reader.load_snapshot(now=NOW)

    assert session.statements
    assert all(isinstance(statement, Select) for statement in session.statements)


@pytest.mark.asyncio
async def test_read_only_reader_and_service_rank_mocked_existing_repository_records() -> None:
    from temce.ranking.service import get_top_opportunities

    class Result:
        def __init__(self, rows):
            self.rows = rows

        def scalars(self):
            return self

        def all(self):
            return self.rows

    class MockSession:
        def __init__(self):
            self.statements = []
            self.responses = [
                [_master()],
                _quote_rows(),
                [],
                [SimpleNamespace(id=7, instrument_id="ins-1")],
                _real_flow(),
            ]

        async def execute(self, statement):
            self.statements.append(statement)
            return Result(self.responses.pop(0))

    session = MockSession()
    result = await get_top_opportunities(session, market=Market.EQUITY, limit=1, now=NOW)

    assert len(result.ranked_opportunities) == 1
    assert result.ranked_opportunities[0].symbol == "AAA"
    assert not result.quarantined_symbols
    assert session.statements
    assert all(isinstance(statement, Select) for statement in session.statements)
