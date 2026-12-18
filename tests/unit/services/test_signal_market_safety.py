from __future__ import annotations

from services.signal_market_safety import classify_execution_state


def test_halted_provider_state_blocks_any_direction() -> None:
    assert classify_execution_state("buy", state="ممنوع-متوقف") == "halted"
    assert classify_execution_state("sell", state="suspended") == "halted"


def test_buy_with_empty_offer_side_is_a_locked_buy_queue() -> None:
    assert (
        classify_execution_state(
            "buy",
            state="مجاز",
            bid_price=100.0,
            bid_volume=5_000.0,
            ask_price=0.0,
            ask_volume=0.0,
        )
        == "locked_buy_queue"
    )


def test_sell_with_empty_bid_side_is_a_locked_sell_queue() -> None:
    assert (
        classify_execution_state(
            "sell",
            state="مجاز",
            bid_price=0.0,
            bid_volume=0.0,
            ask_price=100.0,
            ask_volume=5_000.0,
        )
        == "locked_sell_queue"
    )


def test_allowed_symbol_with_both_sides_is_tradable() -> None:
    assert (
        classify_execution_state(
            "buy",
            state="مجاز",
            bid_price=99.0,
            bid_volume=1_000.0,
            ask_price=101.0,
            ask_volume=1_000.0,
        )
        == "tradable"
    )


def test_missing_provider_state_is_unknown_and_not_assumed_tradable() -> None:
    assert classify_execution_state("buy") == "unknown"
