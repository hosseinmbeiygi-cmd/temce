from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from services.market_signal_product import (
    evaluate_market_signal,
    load_authoritative_metal_snapshot,
    load_authoritative_option_snapshot,
    load_server_accuracy_evidence,
    record_product_signal_pending,
    sign_snapshot,
    verify_snapshot_signature,
)


def _ready_snapshot(asset_class: str = "option") -> dict:
    snapshot = {
        "asset_class": asset_class,
        "symbol": "اختیار-نمونه" if asset_class == "option" else asset_class,
        "source": "test-fixture",
        "observed_at": datetime.now(UTC).isoformat(),
        "status": "confirmed",
        "last_price": 100.0,
        "trend_strength": 0.8,
        "risk_reward": 2.0,
        "liquidity_score": 0.9,
        "entry_price": 101.0,
        "stop_loss_price": 90.0,
        "target1_price": 120.0,
    }
    if asset_class == "option":
        snapshot.update({
            "option_type": "call",
            "strike": 100.0,
            "underlying_price": 102.0,
            "expiry": "2099-12-31",
            "bid": 99.0,
            "ask": 101.0,
            "implied_volatility": 0.35,
            "risk_free_rate": 0.30,
            "risk_free_source": "market_macro_indicators.akhzar_ytm",
        })
    return snapshot


def test_option_signal_requires_out_of_sample_accuracy_gate():
    result = evaluate_market_signal(
        _ready_snapshot(),
        historical_wins=22,
        historical_trades=30,
    )

    assert result["entry_allowed"] is True
    assert result["signal"] == "buy"
    assert result["validation"]["accuracy"] == 22 / 30
    assert result["validation"]["accuracy_gate"] == "passed"


def test_option_signal_accepts_expiry_from_tehran_jalali_contract():
    snapshot = _ready_snapshot()
    snapshot["expiry"] = "1406-01-01"

    result = evaluate_market_signal(snapshot, historical_wins=30, historical_trades=30)

    assert result["entry_allowed"] is True
    assert "option_expiry_invalid" not in result["blocked_reasons"]
    assert "option_expired" not in result["blocked_reasons"]


def test_product_policy_floor_cannot_be_lowered_by_internal_call():
    result = evaluate_market_signal(
        _ready_snapshot(),
        historical_wins=0,
        historical_trades=1,
        target_accuracy=0.0,
        minimum_accuracy_sample=1,
    )

    assert result["entry_allowed"] is False
    assert result["signal"] == "no_entry"
    assert result["validation"]["accuracy_target"] == 0.70
    assert "accuracy_sample_insufficient" in result["blocked_reasons"]


def test_incomplete_option_input_returns_no_entry_with_reasons():
    snapshot = _ready_snapshot()
    snapshot["ask"] = None
    snapshot["bid"] = None

    result = evaluate_market_signal(snapshot, historical_wins=30, historical_trades=30)

    assert result["entry_allowed"] is False
    assert result["signal"] == "no_entry"
    assert "option_quote_incomplete" in result["blocked_reasons"]


def test_accuracy_below_target_blocks_even_when_market_data_is_ready():
    result = evaluate_market_signal(
        _ready_snapshot("gold"),
        historical_wins=20,
        historical_trades=30,
    )

    assert result["entry_allowed"] is False
    assert result["signal"] == "no_entry"
    assert "accuracy_below_target" in result["blocked_reasons"]


def test_gold_signal_builds_a_complete_trade_plan_when_all_gates_pass():
    result = evaluate_market_signal(
        _ready_snapshot("gold"),
        historical_wins=22,
        historical_trades=30,
    )

    assert result["entry_allowed"] is True
    assert result["signal"] == "buy"
    assert result["trade_plan"] == {
        "entry_price": 101.0,
        "stop_loss_price": 90.0,
        "target1_price": 120.0,
        "risk_reward": 2.0,
    }


def test_missing_history_is_fail_closed_for_gold_and_silver():
    result = evaluate_market_signal(_ready_snapshot("silver"), historical_wins=0, historical_trades=0)

    assert result["entry_allowed"] is False
    assert result["signal"] == "no_entry"
    assert "accuracy_sample_insufficient" in result["blocked_reasons"]


def test_neutral_trend_is_not_an_entry_signal():
    snapshot = _ready_snapshot("gold")
    snapshot["trend_strength"] = 0.0

    result = evaluate_market_signal(snapshot, historical_wins=25, historical_trades=30)

    assert result["entry_allowed"] is False
    assert result["signal"] == "no_entry"
    assert "no_directional_edge" in result["blocked_reasons"]


def test_missing_strategy_features_are_distinguished_from_invalid_input():
    snapshot = _ready_snapshot()
    snapshot["risk_reward"] = None
    snapshot["implied_volatility"] = None

    result = evaluate_market_signal(
        snapshot,
        historical_wins=30,
        historical_trades=30,
    )

    assert result["entry_allowed"] is False
    assert "risk_reward_unavailable" in result["blocked_reasons"]
    assert "implied_volatility_unavailable" in result["blocked_reasons"]


def test_option_signal_requires_rate_provenance_and_complete_trade_plan():
    snapshot = _ready_snapshot()
    snapshot.pop("risk_free_rate")
    snapshot.pop("risk_free_source")
    snapshot.pop("target1_price")

    result = evaluate_market_signal(snapshot, historical_wins=30, historical_trades=30)

    assert result["entry_allowed"] is False
    assert "risk_free_rate_unavailable" in result["blocked_reasons"]
    assert "risk_free_source_unavailable" in result["blocked_reasons"]
    assert "trade_plan_unavailable" in result["blocked_reasons"]


def test_option_signal_rejects_inconsistent_buy_trade_plan():
    snapshot = _ready_snapshot()
    snapshot["stop_loss_price"] = 105.0

    result = evaluate_market_signal(snapshot, historical_wins=30, historical_trades=30)

    assert result["entry_allowed"] is False
    assert "trade_plan_inconsistent" in result["blocked_reasons"]


@pytest.mark.asyncio
async def test_server_accuracy_evidence_counts_only_completed_database_outcomes():
    class Scalars:
        def all(self):
            return [True, False, True]

    class Result:
        def scalars(self):
            return Scalars()

    class Session:
        async def execute(self, statement):
            rendered = str(statement)
            assert "signal_accuracy" in rendered
            assert "signal_accuracy.timeframe" in rendered
            assert "signal_accuracy.actual_return_pct IS NOT NULL" in rendered
            assert "signal_accuracy.outcome_set_at >= signal_accuracy.generated_at" in rendered
            return Result()

    wins, trades = await load_server_accuracy_evidence(Session(), _ready_snapshot())

    assert wins == 2
    assert trades == 3


@pytest.mark.asyncio
async def test_server_accuracy_uses_product_source_not_market_snapshot_provenance():
    seen_params = {}

    class Scalars:
        def all(self):
            return [True]

    class Result:
        def scalars(self):
            return Scalars()

    class Session:
        async def execute(self, statement):
            seen_params.update(statement.compile().params)
            return Result()

    wins, trades = await load_server_accuracy_evidence(Session(), _ready_snapshot())

    assert (wins, trades) == (1, 1)
    assert "options-product-v1" in seen_params.values()


@pytest.mark.asyncio
async def test_product_signal_pending_record_is_idempotent_and_point_in_time():
    executed = []

    class Result:
        rowcount = 1

    class Session:
        async def execute(self, statement, params):
            executed.append((str(statement), params))
            return Result()

        async def commit(self):
            executed.append(("commit", {}))

    snapshot = _ready_snapshot()
    snapshot.update({
        "snapshot_id": "option-snapshot-42",
        "observed_at": "2026-12-05T07:00:00+00:00",
    })
    verdict = {
        "signal": "buy",
        "entry_allowed": True,
        "trade_plan": {
            "entry_price": 101.0,
            "stop_loss_price": 90.0,
            "target1_price": 120.0,
            "risk_reward": 2.0,
        },
        "evidence_score": 0.82,
    }

    session = Session()
    signal_id = await record_product_signal_pending(session, snapshot, verdict)
    repeated_signal_id = await record_product_signal_pending(session, snapshot, verdict)

    assert signal_id is not None
    assert repeated_signal_id == signal_id
    statement, params = executed[0]
    assert "signal_accuracy" in statement
    assert "WHERE NOT EXISTS" in statement
    assert params["source"] == "options-product-v1"
    assert params["generated_at"].isoformat() == "2026-12-05T07:00:00"
    assert params["target1_price"] == 120.0
    assert params["stop_loss_price"] == 90.0
    assert executed[-1][0] == "commit"


@pytest.mark.asyncio
async def test_server_accuracy_evidence_fails_closed_on_query_timeout(monkeypatch):
    import services.market_signal_product as product

    monkeypatch.setattr(product, "SERVER_ACCURACY_QUERY_TIMEOUT_SECONDS", 0.001)

    class Session:
        async def execute(self, statement):
            await asyncio.sleep(0.01)

    wins, trades = await load_server_accuracy_evidence(Session(), _ready_snapshot())

    assert (wins, trades) == (0, 0)


@pytest.mark.asyncio
async def test_authoritative_option_snapshot_is_built_from_server_row_and_signed():
    class Mappings:
        def first(self):
            return {
                "symbol": "اختیار-سرور",
                "option_type": "call",
                "strike_price": 100.0,
                "price_last": 4.5,
                "underlying_price_last": 102.0,
                "underlying_price_last_change_pct": 1.2,
                "date_end": "2099-12-31",
                "bid_price_1": 4.2,
                "ask_price_1": 4.5,
                "trade_volume": 100,
                "open_interest": 50,
                "fetched_at": "2026-12-05T07:00:00+00:00",
            }

    class Result:
        def mappings(self):
            return Mappings()

    class Session:
        async def execute(self, statement, params):
            assert "brsapi_option_snapshots" in str(statement)
            assert params == {"symbol": "اختیار-سرور"}
            return Result()

    snapshot = await load_authoritative_option_snapshot(Session(), "اختیار-سرور")

    assert snapshot is not None
    assert snapshot["source"] == "brsapi_option_snapshots"
    assert snapshot["status"] == "confirmed"
    assert snapshot["last_price"] == 4.5
    assert snapshot["trend_strength"] == pytest.approx(0.4)
    assert snapshot["liquidity_score"] == 1.0
    assert snapshot["risk_reward"] == pytest.approx(2.0)
    signature = sign_snapshot(snapshot)
    assert verify_snapshot_signature(snapshot, signature) is True


@pytest.mark.asyncio
async def test_authoritative_metal_snapshot_uses_server_price_and_provider_timestamp():
    class Mappings:
        def first(self):
            return {
                "id": 77,
                "symbol": "XAUUSD",
                "price": 2500.0,
                "change_percent": 1.2,
                "unit": "USD",
                "date": "1405/09/08",
                "time": "12:00",
                "time_unix": 1796300000,
                "fetched_at": "2026-12-03T12:00:00+00:00",
                "source": "brsapi_commodity_prices",
            }

    class Result:
        def mappings(self):
            return Mappings()

    class Session:
        async def execute(self, statement, params):
            rendered = str(statement)
            assert "brsapi_commodity_prices" in rendered
            assert "brsapi_gold_currency_pro_prices" in rendered
            assert params == {"symbol": "XAUUSD"}
            return Result()

    snapshot = await load_authoritative_metal_snapshot(Session(), "gold", "XAUUSD")

    assert snapshot is not None
    assert snapshot["asset_class"] == "gold"
    assert snapshot["source"] == "brsapi_commodity_prices"
    assert snapshot["status"] == "confirmed"
    assert snapshot["last_price"] == 2500.0
    assert snapshot["trend_strength"] == pytest.approx(0.4)
    assert snapshot["snapshot_id"] == "77"
    assert snapshot["entry_price"] == 2500.0
    assert snapshot["stop_loss_price"] < snapshot["entry_price"]
    assert snapshot["target1_price"] > snapshot["entry_price"]


@pytest.mark.asyncio
async def test_authoritative_snapshot_derives_option_inputs_from_server_data():
    class Mappings:
        def first(self):
            return {
                "id": 42,
                "symbol": "اختیار-خودکار",
                "option_type": "call",
                "strike_price": 100.0,
                "price_last": 12.0,
                "underlying_price_last": 102.0,
                "underlying_price_last_change_pct": 1.2,
                "date_end": "2027-12-31",
                "bid_price_1": 32.0,
                "ask_price_1": 36.0,
                "trade_volume": 100,
                "open_interest": 50,
                "akhzar_ytm": 0.30,
                "fetched_at": "2026-12-05T07:00:00+00:00",
            }

    class Result:
        def mappings(self):
            return Mappings()

    class Session:
        async def execute(self, statement, params):
            assert "market_macro_indicators" in str(statement)
            return Result()

    snapshot = await load_authoritative_option_snapshot(Session(), "اختیار-خودکار")

    assert snapshot is not None
    assert snapshot["snapshot_id"] == "42"
    assert snapshot["trend_strength"] == pytest.approx(0.4)
    assert snapshot["risk_free_rate"] == pytest.approx(0.30)
    assert snapshot["risk_free_source"] == "market_macro_indicators.akhzar_ytm"
    assert snapshot["implied_volatility"] is not None
    assert snapshot["entry_price"] == pytest.approx(36.0)
    assert snapshot["stop_loss_price"] < snapshot["entry_price"]
    assert snapshot["target1_price"] > snapshot["entry_price"]
    assert snapshot["risk_reward"] == pytest.approx(2.0)


@pytest.mark.asyncio
async def test_authoritative_option_snapshot_rejects_missing_source_timestamp():
    class Mappings:
        def first(self):
            return {"symbol": "اختیار-ناقص", "fetched_at": None}

    class Result:
        def mappings(self):
            return Mappings()

    class Session:
        async def execute(self, statement, params):
            return Result()

    assert await load_authoritative_option_snapshot(Session(), "اختیار-ناقص") is None


@pytest.mark.asyncio
async def test_authoritative_option_snapshot_fails_closed_on_query_timeout(monkeypatch):
    import services.market_signal_product as product

    monkeypatch.setattr(product, "OPTION_SNAPSHOT_QUERY_TIMEOUT_SECONDS", 0.001)

    class Session:
        async def execute(self, statement, params):
            await asyncio.sleep(0.01)

    assert await load_authoritative_option_snapshot(Session(), "اختیار-کند") is None
