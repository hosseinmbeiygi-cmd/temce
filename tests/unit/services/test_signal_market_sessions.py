from __future__ import annotations

from datetime import datetime, time

from brsapi.fund_nav_schedule import FundNavSession
from jobs.definitions.alert_jobs import _alert_instrument_session_open
from services.signal_market_sessions import resolve_signal_market_open


def test_fixed_income_fund_can_be_open_after_tse_equity_close() -> None:
    late_session = {"صندوق-درآمد-ثابت": FundNavSession(time(12, 30), time(18, 0))}

    assert resolve_signal_market_open(
        session_profile="fund",
        symbol="صندوق-درآمد-ثابت",
        equity_market_open=False,
        now=datetime(2026, 12, 6, 14, 0),
        fund_sessions=late_session,
        holidays=set(),
    ) is True


def test_equity_signal_stays_closed_while_fund_session_is_independent() -> None:
    assert resolve_signal_market_open(
        session_profile="tse_equity",
        symbol="فولاد",
        equity_market_open=False,
        now=datetime(2026, 12, 6, 14, 0),
        fund_sessions={},
        holidays=set(),
    ) is False


def test_unknown_fund_session_fails_closed() -> None:
    assert resolve_signal_market_open(
        session_profile="fund",
        symbol="صندوق-نامعلوم",
        equity_market_open=True,
        now=datetime(2026, 12, 6, 14, 0),
        fund_sessions={},
        holidays=set(),
    ) is False


def test_alert_path_uses_canonical_fund_identity_when_provider_label_is_equity() -> None:
    """A provider ``سهامی`` label must not force ordinary equity hours."""

    late_session = {"صندوق-درآمد-ثابت": FundNavSession(time(12, 30), time(18, 0))}

    assert _alert_instrument_session_open(
        "صندوق-درآمد-ثابت",
        market="stock",  # the legacy alert row/provider label may say سهامی
        now=datetime(2026, 12, 6, 14, 0),
        equity_market_open=False,
        fund_symbols={"صندوق-درآمد-ثابت"},
        fund_sessions=late_session,
    ) is True
