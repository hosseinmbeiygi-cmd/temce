from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from temce.ranking import (
    CandidateSnapshot,
    InstrumentStatus,
    Market,
    MarketBar,
    Observation,
    QuarantineReason,
    filter_eligible,
)

NOW = datetime(2026, 12, 18, 12, tzinfo=UTC)


def _bars(*, source: str = "fixture:equity", observed_at: datetime = NOW - timedelta(hours=1)):
    start = date(2026, 10, 1)
    return [
        MarketBar(
            trade_date=start + timedelta(days=index),
            close=100.0 + index,
            high=101.0 + index,
            low=99.0 + index,
            volume=1000.0 + index,
            turnover=100_000.0 + index * 100,
            source=source,
            observed_at=observed_at,
        )
        for index in range(30)
    ]


def equity(**overrides) -> CandidateSnapshot:
    values = {
        "symbol": "AAA",
        "instrument_id": "instrument-aaa",
        "market": Market.EQUITY,
        "identity_verified": True,
        "status": InstrumentStatus.ACTIVE,
        "quote": Observation(value=129.0, source="fixture:quote", observed_at=NOW - timedelta(hours=1)),
        "order_book_depth": Observation(value=50_000.0, source="fixture:depth", observed_at=NOW - timedelta(hours=1)),
        "bars": _bars(),
        "real_net_flow": Observation(value=25_000.0, source="fixture:flow", observed_at=NOW - timedelta(hours=1)),
    }
    values.update(overrides)
    return CandidateSnapshot(**values)


def test_stale_quote_is_quarantined_instead_of_scored() -> None:
    candidate = equity(
        quote=Observation(
            value=129.0,
            source="fixture:quote",
            observed_at=NOW - timedelta(days=5),
        )
    )
    result = filter_eligible([candidate], now=NOW)
    assert result.eligible_symbols == []
    assert result.quarantined_symbols[0].symbol == "AAA"
    assert QuarantineReason.STALE_QUOTE in result.quarantined_symbols[0].reason_codes


def test_identity_mismatch_and_missing_identity_are_explicitly_quarantined() -> None:
    mismatch = equity(symbol="BAD", identity_verified=False)
    missing = equity(symbol="", instrument_id="")
    result = filter_eligible([mismatch, missing], now=NOW)
    assert result.eligible_symbols == []
    reasons = {entry.symbol: set(entry.reason_codes) for entry in result.quarantined_symbols}
    assert QuarantineReason.IDENTITY_MISMATCH in reasons["BAD"]
    assert QuarantineReason.MISSING_IDENTITY in reasons[""]


def test_stopped_prohibited_unknown_and_no_depth_are_not_rankable() -> None:
    candidates = [
        equity(symbol="HALTED", status=InstrumentStatus.HALTED),
        equity(symbol="BANNED", status=InstrumentStatus.PROHIBITED),
        equity(symbol="UNKNOWN", status=InstrumentStatus.UNKNOWN),
        equity(symbol="NO-DEPTH", order_book_depth=None),
        equity(
            symbol="ZERO-DEPTH",
            order_book_depth=Observation(value=0.0, source="fixture:depth", observed_at=NOW - timedelta(hours=1)),
        ),
    ]
    result = filter_eligible(candidates, now=NOW)
    assert result.eligible_symbols == []
    by_symbol = {entry.symbol: set(entry.reason_codes) for entry in result.quarantined_symbols}
    assert QuarantineReason.HALTED in by_symbol["HALTED"]
    assert QuarantineReason.PROHIBITED in by_symbol["BANNED"]
    assert QuarantineReason.UNKNOWN_STATUS in by_symbol["UNKNOWN"]
    assert QuarantineReason.MISSING_DEPTH in by_symbol["NO-DEPTH"]
    assert QuarantineReason.NO_MARKET_DEPTH in by_symbol["ZERO-DEPTH"]


def test_missing_market_specific_evidence_is_not_filled_with_neutral_score() -> None:
    result = filter_eligible([equity(real_net_flow=None)], now=NOW)
    assert result.eligible_symbols == []
    assert QuarantineReason.MISSING_REAL_FLOW in result.quarantined_symbols[0].reason_codes


def test_duplicate_market_identity_quarantines_all_conflicting_rows() -> None:
    first = equity(symbol="AAA", instrument_id="shared-id")
    second = equity(symbol="AAA-ALIAS", instrument_id="shared-id")
    result = filter_eligible([first, second], now=NOW)
    assert result.eligible_symbols == []
    assert len(result.quarantined_symbols) == 2
    assert all(QuarantineReason.DUPLICATE_IDENTITY in row.reason_codes for row in result.quarantined_symbols)


def test_invalid_numbers_and_naive_timestamps_fail_closed() -> None:
    invalid = equity(
        symbol="NAN",
        quote=Observation(value=float("nan"), source="fixture:quote", observed_at=NOW - timedelta(hours=1)),
    )
    naive = equity(
        symbol="NAIVE", quote=Observation(value=129.0, source="fixture:quote", observed_at=datetime(2026, 12, 18, 11))
    )
    result = filter_eligible([invalid, naive], now=NOW)
    assert result.eligible_symbols == []
    by_symbol = {entry.symbol: set(entry.reason_codes) for entry in result.quarantined_symbols}
    assert QuarantineReason.INVALID_NUMERIC_DATA in by_symbol["NAN"]
    assert QuarantineReason.INVALID_TIMESTAMP in by_symbol["NAIVE"]


def test_per_market_freshness_policy_is_respected() -> None:
    from temce.ranking import EligibilityPolicy, MarketEligibilityPolicy

    candidate = equity(quote=Observation(value=129.0, source="fixture:quote", observed_at=NOW - timedelta(hours=20)))
    policy = EligibilityPolicy(
        by_market={
            Market.EQUITY: MarketEligibilityPolicy(max_data_age=timedelta(hours=12)),
            Market.GOLD_FUND: MarketEligibilityPolicy(max_data_age=timedelta(days=4)),
            Market.FIXED_INCOME: MarketEligibilityPolicy(max_data_age=timedelta(days=4)),
        }
    )
    result = filter_eligible([candidate], now=NOW, policy=policy)
    assert not result.eligible_symbols
    assert QuarantineReason.STALE_QUOTE in result.quarantined_symbols[0].reason_codes
