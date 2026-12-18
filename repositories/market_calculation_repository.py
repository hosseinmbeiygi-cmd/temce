"""Read-only database adapter for the market-calculation service.

The queries are deliberately parameterised and only read: this service never
writes bars, factors or alert state. Bars come from the true-trade-date view
(migration 0109), not ``daily_history.trade_date`` (a fetch date), so the
adjustment axis and ``corporate_action_events.ex_date`` share one calendar.
"""

from __future__ import annotations

from datetime import date
from typing import Protocol

import pandas as pd

from core.database import AsyncSession, text

BAR_COLUMNS = ("date", "open", "high", "low", "close", "volume", "value", "trade_count", "base_volume")
ACTION_COLUMNS = ("ex_date", "action_type", "ratio", "dps")
REAL_LEGAL_COLUMNS = (
    "date",
    "real_buy_count",
    "real_sell_count",
    "legal_buy_count",
    "legal_sell_count",
    "real_buy_volume",
    "real_sell_volume",
    "legal_buy_volume",
    "legal_sell_volume",
    "real_buy_value",
    "real_sell_value",
    "legal_buy_value",
    "legal_sell_value",
)


class MarketCalculationRepository(Protocol):
    """Data access required by :class:`MarketCalculationService`."""

    async def load_bars(
        self,
        symbol: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> pd.DataFrame: ...

    async def load_corporate_actions(self, symbol: str, *, as_of: date) -> pd.DataFrame: ...

    async def load_real_legal(
        self,
        symbol: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> pd.DataFrame: ...


def _numeric(frame: pd.DataFrame, columns: tuple[str, ...]) -> pd.DataFrame:
    for column in columns:
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame


class SqlAlchemyMarketCalculationRepository:
    """Async SQLAlchemy reader for adjusted bars, actions and real/legal flow."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def load_bars(
        self,
        symbol: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> pd.DataFrame:
        conditions = [
            "d.symbol = :symbol",
            "d.trade_date IS NOT NULL",
            "d.price_close IS NOT NULL",
        ]
        params: dict[str, object] = {"symbol": symbol}
        if start_date is not None:
            conditions.append("d.trade_date >= :start_date")
            params["start_date"] = start_date
        if end_date is not None:
            conditions.append("d.trade_date <= :end_date")
            params["end_date"] = end_date
        sql = (
            "SELECT d.trade_date AS date, "
            "COALESCE(d.price_first, d.price_close) AS open, "
            "COALESCE(d.price_max, d.price_close) AS high, "
            "COALESCE(d.price_min, d.price_close) AS low, "
            "d.price_close AS close, COALESCE(d.trade_volume, 0) AS volume, "
            "d.trade_value AS value, d.trade_count AS trade_count, "
            "s.base_volume AS base_volume "
            "FROM vw_daily_history_adjusted d "
            "JOIN symbols s ON s.id = d.symbol_id "
            f"WHERE {' AND '.join(conditions)} "
            "ORDER BY d.trade_date ASC"
        )
        rows = (await self._session.execute(text(sql), params)).mappings().all()
        frame = pd.DataFrame([dict(row) for row in rows], columns=list(BAR_COLUMNS))
        return _numeric(frame, ("open", "high", "low", "close", "volume", "value", "trade_count", "base_volume"))

    async def load_corporate_actions(self, symbol: str, *, as_of: date) -> pd.DataFrame:
        sql = (
            "SELECT c.ex_date, c.action_type, c.ratio, c.dps "
            "FROM corporate_action_events c "
            "JOIN symbols s ON s.id = c.symbol_id "
            "WHERE s.symbol = :symbol AND c.ex_date <= :as_of "
            "ORDER BY c.ex_date ASC, c.action_type ASC"
        )
        rows = (await self._session.execute(text(sql), {"symbol": symbol, "as_of": as_of})).mappings().all()
        frame = pd.DataFrame([dict(row) for row in rows], columns=list(ACTION_COLUMNS))
        return _numeric(frame, ("ratio", "dps"))

    async def load_real_legal(
        self,
        symbol: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> pd.DataFrame:
        conditions = ["s.symbol = :symbol", "r.trade_date IS NOT NULL"]
        params: dict[str, object] = {"symbol": symbol}
        if start_date is not None:
            conditions.append("r.trade_date >= :start_date")
            params["start_date"] = start_date
        if end_date is not None:
            conditions.append("r.trade_date <= :end_date")
            params["end_date"] = end_date
        sql = (
            "SELECT r.trade_date AS date, r.real_buy_count, r.real_sell_count, "
            "r.legal_buy_count, r.legal_sell_count, r.real_buy_volume, "
            "r.real_sell_volume, r.legal_buy_volume, r.legal_sell_volume, "
            "r.real_buy_value, r.real_sell_value, r.legal_buy_value, r.legal_sell_value "
            "FROM daily_real_legal r "
            "JOIN symbols s ON s.id = r.symbol_id "
            f"WHERE {' AND '.join(conditions)} "
            "ORDER BY r.trade_date ASC"
        )
        rows = (await self._session.execute(text(sql), params)).mappings().all()
        frame = pd.DataFrame([dict(row) for row in rows], columns=list(REAL_LEGAL_COLUMNS))
        return _numeric(frame, REAL_LEGAL_COLUMNS[1:])
