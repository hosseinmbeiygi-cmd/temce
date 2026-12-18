"""Authoritative fund identity and NAV observation validity rules."""

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from models.fund import FundModel
from models.instrument_master import InstrumentMasterModel

# ``/Tsetmc/Nav.php`` is a published ETF NAV feed.  Venture/private/project
# and real-estate funds can be valid instruments, but this endpoint returns
# HTTP 424 for them because their NAV is not published through that feed.
# Keeping them out of the dispatch set prevents a known, repeatable provider
# error and leaves room for a separately verified source later.
_NAV_UNSUPPORTED_SUBSECTORS = (
    "جسورانه",
    "خصوصی",
    "پروژه",
    "املاک",
    "مبتنی بر نقره",
)


def _provider_nav_supported(sectors: Iterable[str | None], state: str | None) -> bool:
    """Return whether the BrsApi NAV endpoint is applicable to this instrument."""
    state_text = str(state or "").strip()
    if "متوقف" in state_text or "ممنوع" in state_text:
        return False
    subsection = " ".join(str(value or "").strip() for value in sectors).casefold()
    return not any(marker in subsection for marker in _NAV_UNSUPPORTED_SUBSECTORS)


async def fund_nav_symbols(
    session: Any,
    symbols: Iterable[str],
    *,
    raise_on_error: bool = False,
) -> set[str]:
    """Identify NAV-eligible symbols from exact, unambiguous catalog evidence.

    A historic NAV row, a user alert category, or a string resembling a fund
    is not authoritative. Reject ambiguous ticker reuse because the provider
    takes the ticker, not its canonical instrument ID.
    """
    names = {symbol.strip() for symbol in symbols if isinstance(symbol, str) and symbol.strip()}
    if not names or session is None:
        return set()

    from brsapi.services.sync_service import is_fund_sector

    master_rows = defaultdict(list)
    try:
        master = await session.execute(
            select(
                InstrumentMasterModel.l18, InstrumentMasterModel.id,
                InstrumentMasterModel.cs, InstrumentMasterModel.cs_sub,
                InstrumentMasterModel.m_board, InstrumentMasterModel.state,
            ).where(InstrumentMasterModel.l18.in_(names))
        )
        master_rows_iter = master.all() if hasattr(master, "all") else master if hasattr(master, "__iter__") else ()
        for symbol, instrument_id, *sectors_and_state in master_rows_iter:
            *sectors, state = sectors_and_state
            master_rows[symbol].append((instrument_id, sectors, state))
        funds = await session.execute(
            select(FundModel.symbol, FundModel.instrument_id).where(FundModel.symbol.in_(names))
        )
        fund_rows = funds.all() if hasattr(funds, "all") else funds if hasattr(funds, "__iter__") else ()
        fund_ids = dict(fund_rows)
    except SQLAlchemyError:
        if raise_on_error:
            raise
        return set()

    confirmed = set()
    for symbol in names:
        rows = master_rows[symbol]
        if len(rows) > 1:
            continue
        if not rows:
            if symbol in fund_ids:
                confirmed.add(symbol)
            continue
        instrument_id, sectors, state = rows[0]
        if not _provider_nav_supported(sectors, state):
            continue
        fund_id = fund_ids.get(symbol)
        if fund_id and fund_id != instrument_id:
            continue
        if fund_id == instrument_id or any(is_fund_sector(s) for s in sectors) or symbol in fund_ids and not any(sectors):
            confirmed.add(symbol)
    return confirmed


async def fund_nav_symbol(session: Any, symbol: str, *, raise_on_error: bool = False) -> bool:
    return (
        isinstance(symbol, str)
        and symbol.strip() in await fund_nav_symbols(session, [symbol], raise_on_error=raise_on_error)
    )

async def provider_nav_allowed(symbol: str, session: Any = None) -> bool:
    """Check the current NAV identity before a live provider dispatch."""
    if not isinstance(symbol, str) or not symbol.strip():
        return False
    if session is not None:
        return await fund_nav_symbol(session, symbol)

    from core import database

    # A NAV request must not bootstrap or write a catalog. App/Scheduler
    # startup already initializes the engine; stand-alone callers must use
    # an initialized DB or provide the existing transaction explicitly.
    if database.async_session_factory is None:
        return False
    try:
        async with database.session_scope(readonly=True) as reader:
            return await fund_nav_symbol(reader, symbol)
    except (SQLAlchemyError, OSError, RuntimeError):
        return False


def is_valid_nav_price(value: float | None) -> bool:
    """A bounded, finite, positive issue/redemption observation in rials."""
    return value is not None and 0 < value <= 500_000_000

async def stored_fund_nav_symbols(session: Any) -> set[str]:
    """Return stored NAV ticker candidates only if the catalog confirms them."""
    from brsapi.models.tsetmc import NavRecordModel

    rows = await session.execute(select(NavRecordModel.symbol).distinct())
    return await fund_nav_symbols(session, (symbol for (symbol,) in rows))


def valid_nav_observation_sql(issue: Any, redemption: Any) -> Any:
    """Filter legacy placeholder/invalid rows without modifying history."""
    from sqlalchemy import or_

    valid_issue = (issue > 0) & (issue <= 500_000_000)
    valid_redemption = (redemption > 0) & (redemption <= 500_000_000)
    return (
        or_(valid_issue, valid_redemption)
        & or_(issue.is_(None), valid_issue)
        & or_(redemption.is_(None), valid_redemption)
    )
