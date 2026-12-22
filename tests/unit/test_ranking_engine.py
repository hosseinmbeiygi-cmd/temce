from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest

from temce.ranking import (
    CandidateSnapshot,
    ConfidenceLevel,
    IndexObservation,
    InstrumentStatus,
    Market,
    MarketBar,
    Observation,
    QuarantineReason,
    rank_opportunities,
)

NOW = datetime(2026, 12, 18, 12, tzinfo=UTC)
SOURCE = "fixture:ranking-contract"


def _bars(*, symbol_offset: float = 0.0, turnover: float = 250_000.0, count: int = 40):
    start = date(2026, 10, 1)
    rows = []
    for index in range(count):
        close = 100.0 + symbol_offset + index * 0.5
        rows.append(
            MarketBar(
                trade_date=start + timedelta(days=index),
                close=close,
                high=close + 1.0,
                low=close - 1.0,
                volume=10_000.0 + index * 100.0,
                turnover=turnover + index * 1_000.0,
                source=SOURCE,
                observed_at=NOW - timedelta(hours=1),
            )
        )
    return rows


def _equity(
    symbol: str,
    *,
    offset: float = 0.0,
    turnover: float = 250_000.0,
    real_flow: float | None = None,
    instrument_id: str | None = None,
):
    bars = _bars(symbol_offset=offset, turnover=turnover)
    return CandidateSnapshot(
        symbol=symbol,
        instrument_id=instrument_id or f"instrument-{symbol}",
        market=Market.EQUITY,
        identity_verified=True,
        status=InstrumentStatus.ACTIVE,
        quote=Observation(value=bars[-1].close, source=SOURCE, observed_at=NOW - timedelta(hours=1)),
        order_book_depth=Observation(value=500_000.0, source=SOURCE, observed_at=NOW - timedelta(hours=1)),
        bars=bars,
        real_net_flow=Observation(
            value=real_flow if real_flow is not None else 15_000.0 + offset * 100,
            source=SOURCE,
            observed_at=NOW - timedelta(hours=1),
        ),
    )


def _gold_fund(symbol: str, *, premium_pct: float, underlying_shift: float = 0.0):
    fund_bars = _bars(symbol_offset=underlying_shift, turnover=400_000.0)
    base = 100.0
    price = base * (1 + premium_pct / 100)
    underlying = [
        MarketBar(
            trade_date=row.trade_date,
            close=200.0 + index * 0.8,
            high=201.0 + index * 0.8,
            low=199.0 + index * 0.8,
            volume=100_000.0,
            turnover=1_000_000.0,
            source="fixture:gold-benchmark",
            observed_at=NOW - timedelta(hours=1),
        )
        for index, row in enumerate(fund_bars)
    ]
    return CandidateSnapshot(
        symbol=symbol,
        instrument_id=f"instrument-{symbol}",
        market=Market.GOLD_FUND,
        identity_verified=True,
        status=InstrumentStatus.ACTIVE,
        quote=Observation(value=price, source=SOURCE, observed_at=NOW - timedelta(hours=1)),
        order_book_depth=Observation(value=700_000.0, source=SOURCE, observed_at=NOW - timedelta(hours=1)),
        bars=fund_bars,
        nav_per_unit=Observation(value=base, source="fixture:nav", observed_at=NOW - timedelta(hours=1)),
        underlying_bars=underlying,
    )


def _fixed_income(symbol: str, *, growth: float, volatility: float = 0.001, turnover: float = 150_000.0):
    bars = _bars(turnover=turnover)
    index_values = []
    for i, row in enumerate(bars):
        value = 100.0 * (1.0 + growth) ** (i / (len(bars) - 1))
        # Small deterministic variation makes realized volatility measurable.
        value *= 1.0 + volatility * ((i % 3) - 1)
        index_values.append(
            IndexObservation(
                observation_date=row.trade_date,
                value=value,
                source="fixture:total-return-index",
                observed_at=NOW - timedelta(hours=1),
            )
        )
    return CandidateSnapshot(
        symbol=symbol,
        instrument_id=f"instrument-{symbol}",
        market=Market.FIXED_INCOME,
        identity_verified=True,
        status=InstrumentStatus.ACTIVE,
        quote=Observation(value=101.0, source=SOURCE, observed_at=NOW - timedelta(hours=1)),
        order_book_depth=Observation(value=300_000.0, source=SOURCE, observed_at=NOW - timedelta(hours=1)),
        bars=bars,
        total_return_index=index_values,
    )


def test_equity_ranking_is_explainable_normalized_and_deterministic_on_ties() -> None:
    candidates = [
        _equity("BBB", offset=0.0, turnover=250_000.0),
        _equity("AAA", offset=0.0, turnover=250_000.0),
        _equity("CCC", offset=0.0, turnover=400_000.0, real_flow=180_000.0),
    ]

    result = rank_opportunities(candidates, now=NOW)

    assert [row.symbol for row in result.ranked_opportunities] == ["CCC", "AAA", "BBB"]
    assert [row.rank for row in result.ranked_opportunities] == [1, 2, 3]
    assert all(0 <= row.composite_score <= 100 for row in result.ranked_opportunities)
    tied = result.ranked_opportunities[1:]
    assert tied[0].composite_score == tied[1].composite_score
    assert set(tied[0].score_breakdown) == {
        "liquidity",
        "momentum",
        "real_money_flow",
        "volume_confirmation",
        "support_resistance",
        "return_to_volatility",
    }
    assert sum(component.weight for component in tied[0].score_breakdown.values()) == pytest.approx(1.0)
    assert all(component.source for component in tied[0].score_breakdown.values())
    assert tied[0].data_provenance.validation_status == "VALIDATED"
    assert tied[0].confidence in set(ConfidenceLevel)


def test_gold_fund_ranking_exposes_nav_premium_and_underlying_correlation() -> None:
    result = rank_opportunities(
        [
            _gold_fund("GOLD-DISCOUNT", premium_pct=-2.0),
            _gold_fund("GOLD-PREMIUM", premium_pct=3.0),
        ],
        now=NOW,
    )

    assert [row.symbol for row in result.ranked_opportunities] == ["GOLD-DISCOUNT", "GOLD-PREMIUM"]
    first = result.ranked_opportunities[0]
    assert {"nav_premium", "underlying_correlation", "liquidity", "momentum", "return_to_volatility"} == set(
        first.score_breakdown
    )
    assert first.score_breakdown["nav_premium"].raw_value == pytest.approx(-2.0)
    assert "fixture:nav" in first.data_provenance.sources["nav_premium"].source
    assert "fixture:ranking-contract" in first.data_provenance.sources["nav_premium"].source


def test_fixed_income_yield_and_volatility_come_from_dated_total_return_index() -> None:
    result = rank_opportunities(
        [
            _fixed_income("FI-HIGHER-RETURN", growth=0.08, volatility=0.001),
            _fixed_income("FI-LOWER-RETURN", growth=0.03, volatility=0.003),
        ],
        now=NOW,
    )

    assert [row.symbol for row in result.ranked_opportunities] == ["FI-HIGHER-RETURN", "FI-LOWER-RETURN"]
    first = result.ranked_opportunities[0]
    assert first.score_breakdown["effective_annual_yield"].raw_value > 0
    assert first.score_breakdown["nav_volatility"].raw_value >= 0
    assert first.data_provenance.sources["effective_annual_yield"].source == "fixture:total-return-index"


def test_missing_required_gold_nav_never_becomes_zero_score() -> None:
    candidate = _gold_fund("GOLD-NO-NAV", premium_pct=0.0).model_copy(update={"nav_per_unit": None})

    result = rank_opportunities([candidate], now=NOW)

    assert not result.ranked_opportunities
    assert QuarantineReason.MISSING_NAV in result.quarantined_symbols[0].reason_codes


def test_nonpositive_nav_is_quarantined_as_invalid_input() -> None:
    candidate = _gold_fund("GOLD-ZERO-NAV", premium_pct=0.0).model_copy(
        update={"nav_per_unit": Observation(value=0.0, source="fixture:nav", observed_at=NOW - timedelta(hours=1))}
    )

    result = rank_opportunities([candidate], now=NOW)

    assert not result.ranked_opportunities
    assert QuarantineReason.INVALID_MARKET_DATA in result.quarantined_symbols[0].reason_codes


def test_ranked_opportunity_serializes_to_versionable_json_contract() -> None:
    result = rank_opportunities([_equity("AAA"), _equity("BBB", offset=1.0)], now=NOW)

    payload = result.ranked_opportunities[0].model_dump(mode="json")
    encoded = json.dumps(payload)

    assert {
        "schema_version",
        "symbol",
        "market",
        "rank",
        "composite_score",
        "score_breakdown",
        "data_provenance",
        "invalidation_triggers",
    }.issubset(payload)
    assert payload["schema_version"] == "1.0"
    assert payload["data_provenance"]["validation_status"] == "VALIDATED"
    assert payload["invalidation_triggers"]
    assert json.loads(encoded)["rank"] == 1


def test_each_market_is_ranked_in_its_own_group() -> None:
    result = rank_opportunities(
        [
            _equity("EQ"),
            _gold_fund("GOLD", premium_pct=-1.0),
            _fixed_income("FI", growth=0.06),
        ],
        now=NOW,
    )

    assert len(result.ranked_opportunities) == 3
    assert {row.market for row in result.ranked_opportunities} == {Market.EQUITY, Market.GOLD_FUND, Market.FIXED_INCOME}
    assert all(row.rank == 1 for row in result.ranked_opportunities)
