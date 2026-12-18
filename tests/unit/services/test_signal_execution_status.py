"""TDD contract for dated quote execution provenance."""

from services.signal_execution_status import (
    EXECUTION_HALTED,
    EXECUTION_LOCKED_BUY_QUEUE,
    EXECUTION_LOCKED_SELL_QUEUE,
    EXECUTION_TRADABLE,
    EXECUTION_UNKNOWN,
    classify_execution_status,
)


def test_missing_market_state_fails_closed() -> None:
    assert classify_execution_status(
        state=None,
        price=100.0,
        low_limit=95.0,
        high_limit=105.0,
        bid_volume=10,
        ask_volume=10,
    ) == EXECUTION_UNKNOWN


def test_halted_market_state_is_not_fillable() -> None:
    assert classify_execution_status(
        state="ممنوع-متوقف",
        price=100.0,
        low_limit=95.0,
        high_limit=105.0,
        bid_volume=10,
        ask_volume=10,
    ) == EXECUTION_HALTED


def test_upper_limit_one_sided_book_is_locked_buy_queue() -> None:
    assert classify_execution_status(
        state="مجاز",
        price=105.0,
        low_limit=95.0,
        high_limit=105.0,
        bid_volume=1000,
        ask_volume=0,
    ) == EXECUTION_LOCKED_BUY_QUEUE


def test_lower_limit_one_sided_book_is_locked_sell_queue() -> None:
    assert classify_execution_status(
        state="مجاز",
        price=95.0,
        low_limit=95.0,
        high_limit=105.0,
        bid_volume=0,
        ask_volume=1000,
    ) == EXECUTION_LOCKED_SELL_QUEUE


def test_allowed_two_sided_book_is_tradable() -> None:
    assert classify_execution_status(
        state="مجاز",
        price=100.0,
        low_limit=95.0,
        high_limit=105.0,
        bid_volume=1000,
        ask_volume=900,
    ) == EXECUTION_TRADABLE
