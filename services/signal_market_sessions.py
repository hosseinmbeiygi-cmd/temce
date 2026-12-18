"""Per-instrument market-session resolution for signal execution gates."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from zoneinfo import ZoneInfo

from brsapi.fund_nav_schedule import FundNavSession, is_fund_nav_open, load_fund_nav_sessions
from brsapi.services.sync_service import is_fund_sector
from core.logging import get_logger

logger = get_logger(__name__)


def signal_session_profile_for(
    symbol: str,
    *,
    sector: str | None = None,
    fund_type: str | None = None,
    fund_sessions: Mapping[str, FundNavSession] | None = None,
    fund_symbols: set[str] | frozenset[str] | None = None,
) -> str:
    """Classify the Tehran session from instrument evidence, not market label.

    BrsApi ``AllSymbols.php?type=1`` deliberately mixes equities, ETFs and
    funds.  Therefore ``market='stock'`` or a sector label such as ``سهامی``
    is not sufficient to choose the 09:00–12:30 session.  An explicit
    per-symbol session, a persisted fund identity/type, or an evidenced fund
    sector selects the fund session; otherwise the ordinary TSE session is
    retained for backward compatibility.
    """
    normalized_symbol = str(symbol or "").strip()
    if normalized_symbol and fund_sessions and normalized_symbol in fund_sessions:
        return "fund"
    if normalized_symbol and fund_symbols and normalized_symbol in fund_symbols:
        return "fund"
    if fund_type is not None and str(fund_type).strip():
        return "fund"
    if is_fund_sector(sector):
        return "fund"
    return "tse_equity"


def resolve_signal_market_open(
    *,
    session_profile: str,
    symbol: str,
    equity_market_open: bool | None,
    now: datetime | None = None,
    fund_sessions: Mapping[str, FundNavSession] | None = None,
    holidays: set | frozenset | None = None,
) -> bool | None:
    """Resolve execution availability without conflating equity and fund hours.

    ``stock`` snapshots can contain both ordinary equities and ETFs/funds.  A
    closed 09:00–12:30 equity session therefore cannot be used as a global
    stop.  Fund sessions are explicit/configured and default conservatively to
    the ordinary fund window; an invalid schedule is unknown and fails closed.
    """

    profile = str(session_profile or "").strip().lower()
    if profile in {"tse_equity", "equity", "stock"}:
        return equity_market_open

    if profile in {"fund", "fixed_income_fund", "etf_fund"}:
        try:
            current = now or datetime.now(ZoneInfo("Asia/Tehran"))
            sessions = fund_sessions if fund_sessions is not None else load_fund_nav_sessions()
            return is_fund_nav_open(
                current,
                symbol=symbol,
                sessions=sessions,
                holidays=holidays,
            )
        except Exception:  # noqa: BLE001 — unknown session must block execution
            logger.warning("Fund session resolution failed for %s", symbol, exc_info=True)
            return None

    return None
