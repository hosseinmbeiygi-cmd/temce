from datetime import date, datetime

from sqlalchemy import BigInteger, Date, DateTime, Float, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base, TimestampMixin


class QuoteModel(TimestampMixin, Base):
    __tablename__ = "quotes"
    # Composite for history queries (symbol IN (...) ORDER BY date DESC).
    # Matches migration 0063; mirrors the VARCHAR date column this schema uses.
    __table_args__ = (
        Index("ix_quotes_symbol_date", "symbol", "date"),
    )

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    instrument_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    symbol: Mapped[str | None] = mapped_column(String(50), index=True)
    price_close: Mapped[float | None] = mapped_column(Float)
    price_open: Mapped[float | None] = mapped_column(Float)
    price_high: Mapped[float | None] = mapped_column(Float)
    price_low: Mapped[float | None] = mapped_column(Float)
    price_last: Mapped[float | None] = mapped_column(Float)
    price_change: Mapped[float | None] = mapped_column(Float)
    price_change_pct: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[int | None] = mapped_column(BigInteger)
    value: Mapped[float | None] = mapped_column(Float)
    trade_count: Mapped[int | None] = mapped_column(BigInteger)
    price_yesterday: Mapped[float | None] = mapped_column(Float)
    price_first: Mapped[float | None] = mapped_column(Float)
    price_max: Mapped[float | None] = mapped_column(Float)
    price_min: Mapped[float | None] = mapped_column(Float)
    ask_price: Mapped[float | None] = mapped_column(Float)
    ask_volume: Mapped[int | None] = mapped_column(BigInteger)
    bid_price: Mapped[float | None] = mapped_column(Float)
    bid_volume: Mapped[int | None] = mapped_column(BigInteger)
    time: Mapped[str | None] = mapped_column(String(20))
    date: Mapped[str | None] = mapped_column(String(20), index=True)
    gregorian_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    shamsi_date: Mapped[str | None] = mapped_column(String(10), index=True)
    timeframe: Mapped[str | None] = mapped_column(String(10), server_default="1d")
    data_source: Mapped[str | None] = mapped_column(String(20), server_default="tsetmc")
    # Dated execution provenance. NULL is intentional for legacy rows; signal
    # outcome evaluation must fail closed until an authoritative state exists.
    market_state: Mapped[str | None] = mapped_column(String(50), nullable=True)
    price_lowest_allowed: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_highest_allowed: Mapped[float | None] = mapped_column(Float, nullable=True)
    execution_status: Mapped[str | None] = mapped_column(String(30), nullable=True, index=True)
    execution_status_source: Mapped[str | None] = mapped_column(String(100), nullable=True)
    execution_status_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
