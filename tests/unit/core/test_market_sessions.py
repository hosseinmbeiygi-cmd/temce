from __future__ import annotations

from datetime import datetime, time


def test_market_session_bours_open():
    from core.time.market_sessions import MarketSession

    session = MarketSession()
    open_time = time(9, 0)
    close_time = time(12, 30)
    assert session.is_open(open_time, close_time, current_time=time(10, 0)) is True


def test_market_session_bours_closed():
    from core.time.market_sessions import MarketSession

    session = MarketSession()
    open_time = time(9, 0)
    close_time = time(12, 30)
    assert session.is_open(open_time, close_time, current_time=time(14, 0)) is False


def test_market_session_before_open():
    from core.time.market_sessions import MarketSession

    session = MarketSession()
    open_time = time(9, 0)
    close_time = time(12, 30)
    assert session.is_open(open_time, close_time, current_time=time(8, 0)) is False


def test_market_session_pre_open():
    from core.time.market_sessions import MarketSession

    session = MarketSession()
    assert session.is_pre_open(current_time=time(8, 44)) is False
    assert session.is_pre_open(current_time=time(8, 45)) is True
    assert session.is_pre_open(current_time=time(9, 30)) is False


def test_pre_open_is_not_a_tradable_market_session():
    from core.time.market_sessions import get_current_session, is_market_open

    before_preopen = get_current_session(datetime(2026, 1, 5, 8, 44))
    preopen = get_current_session(datetime(2026, 1, 5, 8, 45))

    assert before_preopen.name == "closed"
    assert preopen.name == "pre_open"
    assert is_market_open(datetime(2026, 1, 5, 8, 45)) is False
    assert is_market_open(datetime(2026, 1, 5, 9, 1)) is True


def test_market_session_post_close():
    from core.time.market_sessions import MarketSession

    session = MarketSession()
    assert session.is_post_close(current_time=time(13, 0)) is True
    assert session.is_post_close(current_time=time(10, 0)) is False


def test_market_session_weekend():
    from core.time.market_sessions import MarketSession

    session = MarketSession()
    assert session.is_weekend("Thursday") is True
    assert session.is_weekend("Friday") is True
    assert session.is_weekend("Saturday") is False
